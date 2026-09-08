"""
Workflow Scheduler Engine — scheduling, triggers, and persistence.

Responsibilities:
  1. Manage schedule registrations (cron, interval, webhook, event)
  2. Periodic evaluation of triggers
  3. Webhook and event handling
  4. Schedule persistence to disk (JSON)
  5. Crash recovery on restart

Dependencies:
  - WorkflowExecutor (required): executes workflows when triggered
  - WorkflowRegistry (optional): looks up workflow definitions by ID
"""

import asyncio
import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from model_harness.workflow.dtos import (
    Schedule,
    TriggerType,
    WorkflowDefinition5,
)
from model_harness.workflow.executor import WorkflowExecutor

logger = logging.getLogger(__name__)


def _profile_loop_thread(scheduler, data_dir, policy):
    """Background-thread entry for a SCHEDULED autopilot cycle.

    The scheduler fires ``profile-loop`` from its async event loop; the
    engine's optimize runner needs ``asyncio.run``, so the whole cycle
    runs here in a dedicated thread (never nested in the scheduler loop).
    The summary artifact on disk is the durable record.
    """
    from model_harness.workflow.loop_runner import run_autopilot_real
    try:
        run_autopilot_real(
            scheduler=scheduler, data_dir=data_dir, policy=policy,
            stagger=True)  # scheduled: apply per-model interval_weeks slots
    except Exception:
        logger.warning("scheduled profile-loop cycle failed", exc_info=True)


# Safe schedule IDs: letters, digits, underscore, hyphen only. Used to
# prevent path traversal (H7) when persisting schedules to disk.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _sanitize_id(schedule_id: str) -> str:
    """Return a filename-safe form of a schedule id.

    Rejects anything containing path separators or traversal segments.
    Raises ValueError if the id is empty or contains unsafe characters.
    """
    if not schedule_id or not _SAFE_ID_RE.match(schedule_id):
        raise ValueError(
            f"Invalid schedule id {schedule_id!r}: must match "
            f"^[A-Za-z0-9_-]+$ (no path separators or traversal)."
        )
    return schedule_id


class WorkflowSchedulerEngine:
    """Schedules and triggers workflow executions.

    Args:
        executor: The WorkflowExecutor to run workflows.
        storage_path: Directory for schedule persistence.
    """

    def __init__(
        self,
        executor: WorkflowExecutor,
        storage_path: str = "schedules",
    ) -> None:
        self.executor = executor
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)

        self._schedules: dict[str, Schedule] = {}
        self._running = False
        self._webhook_routes: dict[str, str] = {}  # path -> schedule_id
        self._event_listeners: dict[str, list[str]] = {}  # event_type -> [sids]
        self._workflows: dict[str, WorkflowDefinition5] = {}  # wf_id -> def
        # Strong references to background execution tasks so they are not
        # garbage-collected before completing (M7). Cleared as tasks finish.
        self._bg_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ #
    # Workflow Registration
    # ------------------------------------------------------------------ #

    def register_workflow(self, workflow: WorkflowDefinition5) -> None:
        """Register a workflow definition for scheduling.

        Args:
            workflow: The workflow definition to register.
        """
        self._workflows[workflow.id] = workflow
        logger.info(
            "Registered workflow '%s' (%d steps)",
            workflow.id, len(workflow.steps),
        )

    def get_workflow(self, workflow_id: str) -> Optional[WorkflowDefinition5]:
        """Look up a registered workflow definition."""
        return self._workflows.get(workflow_id)

    def list_workflows(self) -> list[str]:
        """List all registered workflow IDs."""
        return list(self._workflows.keys())

    # ------------------------------------------------------------------ #
    # Schedule Management
    # ------------------------------------------------------------------ #

    def add_schedule(self, schedule: Schedule) -> None:
        """Register a new schedule.

        Args:
            schedule: The schedule to register.

        Raises:
            ValueError: If the schedule id contains unsafe characters.
        """
        _sanitize_id(schedule.id)  # H7: reject path-traversal ids
        self._schedules[schedule.id] = schedule
        self._persist_schedule(schedule)

        # Register routes
        if schedule.trigger_type == TriggerType.WEBHOOK and schedule.webhook_path:
            self._webhook_routes[schedule.webhook_path] = schedule.id
            if not schedule.webhook_secret:
                logger.info(
                    "Schedule '%s' webhook has no webhook_secret — triggers "
                    "to path '%s' are accepted unauthenticated (set "
                    "webhook_secret to opt into HMAC-SHA256 verification)",
                    schedule.id, schedule.webhook_path,
                )
        elif schedule.trigger_type == TriggerType.EVENT and schedule.event_type:
            self._event_listeners.setdefault(schedule.event_type, []).append(
                schedule.id
            )

        logger.info(
            "Schedule '%s' added: workflow='%s', trigger=%s",
            schedule.id, schedule.workflow_id, schedule.trigger_type,
        )

    def remove_schedule(self, schedule_id: str) -> bool:
        """Remove a schedule.

        Returns True if the schedule was found and removed.
        """
        schedule = self._schedules.pop(schedule_id, None)
        if schedule is None:
            return False

        # Clean up routes
        if schedule.trigger_type == TriggerType.WEBHOOK and schedule.webhook_path:
            self._webhook_routes.pop(schedule.webhook_path, None)
        elif schedule.trigger_type == TriggerType.EVENT and schedule.event_type:
            listeners = self._event_listeners.get(schedule.event_type, [])
            if schedule_id in listeners:
                listeners.remove(schedule_id)

        # Remove persisted file
        try:
            safe_id = _sanitize_id(schedule_id)
        except ValueError:
            # Unknown / unsafe id: nothing on disk to remove.
            logger.warning(
                "Refusing to remove schedule with unsafe id %r", schedule_id
            )
            return True
        filepath = self.storage_path / f"{safe_id}.json"
        if filepath.exists():
            filepath.unlink()

        logger.info("Schedule '%s' removed", schedule_id)
        return True

    def get_schedule(self, schedule_id: str) -> Optional[Schedule]:
        """Look up a schedule by ID."""
        return self._schedules.get(schedule_id)

    def list_schedules(self) -> list[Schedule]:
        """Return all registered schedules."""
        return list(self._schedules.values())

    def list_schedules_as_dict(self) -> list[dict]:
        """Return all schedules as a list of dicts (for API output)."""
        return [s.to_dict() for s in self._schedules.values()]

    # ------------------------------------------------------------------ #
    # Scheduler Loop
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        """Start the scheduler loop (runs until stop() is called)."""
        self._running = True
        self._load_schedules()
        logger.info(
            "Scheduler started with %d schedules", len(self._schedules)
        )

        while self._running:
            now = datetime.now()
            # Each registered schedule is evaluated every tick. Previously
            # this block was dedented out of the for-loop, which left
            # `schedule` unbound (NameError) when no schedules existed and
            # caused only the last-iterated schedule to ever fire. The
            # enabled-filter and the trigger both belong INSIDE the loop.
            for schedule in list(self._schedules.values()):
                if not schedule.enabled:
                    continue
                if self._should_run(schedule, now):
                    schedule.last_run = now
                    schedule.next_run = self._compute_next_run(schedule)
                    self._persist_schedule(schedule)
                    task = asyncio.create_task(
                        self._trigger_workflow(schedule)
                    )
                    # Keep a strong reference so the task is not GC'd before
                    # it completes, and surface otherwise-silent exceptions
                    # (M7).
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
            await asyncio.sleep(1)  # Check every second (AC-5.17: <1s drift)

    async def stop(self) -> None:
        """Stop the scheduler loop and await in-flight background tasks."""
        self._running = False
        # Allow background workflow executions to finish (M7): without this
        # their exceptions were silently dropped on interpreter shutdown.
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        logger.info("Scheduler stopped")

    # ------------------------------------------------------------------ #
    # Webhook signature verification (C2)
    # ------------------------------------------------------------------ #

    @staticmethod
    def compute_webhook_signature(secret: str, payload: dict) -> str:
        """Compute the HMAC-SHA256 signature for a webhook payload.

        Callers distribute the configured ``secret`` to webhook senders,
        who must compute the same signature over the JSON-serialised
        payload and pass it to :meth:`handle_webhook` as ``signature``.
        """
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        return hmac.new(
            secret.encode("utf-8"), body, hashlib.sha256
        ).hexdigest()

    def _verify_webhook_signature(
        self, schedule: Schedule, payload: dict, signature: Optional[str]
    ) -> bool:
        """Return True if the webhook request is authenticated.

        - If the schedule has no ``webhook_secret`` configured, the webhook
          is accepted without a signature (backward-compatible; the operator
          has not opted this route into authentication).
        - If a secret IS configured, a matching ``signature`` is required.
          Comparison is constant-time to resist timing attacks.
        """
        if not schedule.webhook_secret:
            return True
        if not signature:
            return False
        expected = self.compute_webhook_signature(
            schedule.webhook_secret, payload
        )
        return hmac.compare_digest(expected, signature)

    # ------------------------------------------------------------------ #
    # Trigger Evaluation
    # ------------------------------------------------------------------ #

    def _should_run(
        self, schedule: Schedule, now: datetime
    ) -> bool:
        """Check if a schedule should trigger now.

        For cron: checks if the next scheduled time has passed.
        For interval: checks if enough time has elapsed since last_run.
        """
        if schedule.trigger_type == TriggerType.CRON:
            return self._check_cron(schedule, now)
        elif schedule.trigger_type == TriggerType.INTERVAL:
            if schedule.last_run is None:
                return True
            elapsed = (now - schedule.last_run).total_seconds()
            return elapsed >= schedule.interval_seconds
        return False

    def _check_cron(
        self, schedule: Schedule, now: datetime
    ) -> bool:
        """Check if a cron schedule should fire.

        Uses croniter if available, otherwise falls back to simple matching.
        """
        if schedule.last_run is None:
            return True

        try:
            from croniter import croniter

            base = croniter(schedule.cron_expr, schedule.last_run)
            next_time = base.get_next(datetime)
            return next_time <= now

        except ImportError:
            logger.warning(
                "croniter not installed; cron schedule '%s' "
                "will use simple matching",
                schedule.id,
            )
            return self._simple_cron_match(schedule, now)

    def _simple_cron_match(
        self, schedule: Schedule, now: datetime
    ) -> bool:
        """Simple cron matching without croniter (basic interval check).

        Only supports simple patterns like "*/N * * * *".
        """
        if schedule.last_run is None:
            return True

        parts = schedule.cron_expr.split()
        if len(parts) != 5:
            return False

        # Simple minute-based fallback
        minute_part = parts[0]
        if minute_part.startswith("*/"):
            try:
                interval = int(minute_part[2:])
                elapsed = (now - schedule.last_run).total_seconds()
                return elapsed >= interval * 60
            except ValueError:
                pass
        return False

    def _compute_next_run(
        self, schedule: Schedule
    ) -> Optional[datetime]:
        """Compute the next run time for a schedule."""
        now = datetime.now()
        if schedule.trigger_type == TriggerType.CRON:
            try:
                from croniter import croniter
                base = croniter(schedule.cron_expr, now)
                return base.get_next(datetime)
            except ImportError:
                return now + timedelta(minutes=1)
        elif schedule.trigger_type == TriggerType.INTERVAL:
            return now + timedelta(seconds=schedule.interval_seconds)
        return None

    # ------------------------------------------------------------------ #
    # Workflow Triggering
    # ------------------------------------------------------------------ #

    async def _trigger_workflow(self, schedule: Schedule) -> None:
        """Execute the scheduled workflow."""
        workflow_def = self._workflows.get(schedule.workflow_id)
        if workflow_def is None:
            logger.error(
                "Schedule '%s' references unknown workflow '%s'",
                schedule.id, schedule.workflow_id,
            )
            return
        # Built-in profile-loop (autopilot): short-circuit the placeholder
        # DAG and run the engine in a background thread. Gated by the
        # policy's autonomy — 'manual' skips unattended runs. The
        # placeholder SLEEP step never executes.
        if schedule.workflow_id == "profile-loop":
            import threading
            from model_harness.workflow.loop_policy import load_policy
            try:
                data_dir = str(Path(self.storage_path).parent)
                policy = load_policy(data_dir)
                if policy.get("autonomy") == "manual":
                    logger.info(
                        "profile-loop schedule '%s' skipped: autonomy=manual",
                        schedule.id)
                    return
                threading.Thread(
                    target=_profile_loop_thread,
                    args=(self, data_dir, policy),
                    daemon=True,
                ).start()
            except Exception:
                logger.warning("profile-loop trigger failed", exc_info=True)
            return

        initial_vars = dict(schedule.initial_vars)
        if schedule.model_id:
            initial_vars.setdefault("model_id", schedule.model_id)
        # Built-in profile-optimize job: compute the diagnosis
        # deterministically BEFORE the agent step (never LLM-derived) and
        # hand the agent its paths via workflow vars.
        if schedule.workflow_id == "profile-optimize":
            try:
                from model_harness.workflow.profile_job import (
                    prepare_run_vars,
                )
                data_dir = str(Path(self.storage_path).parent)
                initial_vars = prepare_run_vars(data_dir, initial_vars)
            except Exception:
                logger.warning(
                    "profile-optimize diagnosis prep failed", exc_info=True)
                return
        ctx = await self.executor.execute(
            workflow_def,
            initial_vars=initial_vars,
            triggered_by=f"schedule:{schedule.id}",
        )
        status = (
            ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status)
        )
        # Per-run cost tracking (fail-open — never fails the run).
        try:
            from model_harness.workflow.job_runs import record_job_run
            record_job_run(
                ctx,
                schedule_id=schedule.id,
                initial_vars=initial_vars,
                data_dir=str(Path(self.storage_path).parent),
            )
        except Exception:
            logger.warning("job-run cost record failed", exc_info=True)
        logger.info(
            "Scheduled workflow '%s' executed: status=%s, exec=%s",
            schedule.workflow_id,
            status,
            ctx.execution_id,
        )
        # Built-in wiki-update job: leave a reviewable diff artifact after
        # a successful scheduled run (mechanical, fail-open). Failed or
        # cancelled runs produce no diff.
        if schedule.workflow_id == "wiki-update" and status == "completed":
            try:
                from model_harness.workflow.wiki_job import write_update_diff
                write_update_diff(execution_id=ctx.execution_id)
            except Exception:
                logger.warning("wiki-update diff write failed", exc_info=True)
        # Built-in profile-optimize job: deterministic proposal writer —
        # the agent returns the proposal as marked output (its file tools
        # are workspace-scoped, not this repo); this post-step persists
        # it. Runs BEFORE the eval hook, which reads the patch file.
        if schedule.workflow_id == "profile-optimize" and status == "completed":
            try:
                from model_harness.workflow.profile_job import (
                    write_proposal_from_output,
                )
                step_out = (getattr(ctx, "step_results", {}) or {}).get(
                    "propose", {})
                write_proposal_from_output(
                    initial_vars,
                    step_out.get("output_full") or step_out.get("output"))
            except Exception:
                logger.warning(
                    "profile-optimize proposal write failed", exc_info=True)
        # Built-in profile-optimize job: optional auto-evaluation of the
        # proposal patch (toggle-gated, fail-open — never fails the run).
        if schedule.workflow_id == "profile-optimize" and status == "completed":
            try:
                from model_harness.workflow.profile_job import (
                    maybe_evaluate_proposal,
                )
                maybe_evaluate_proposal(initial_vars)
            except Exception:
                logger.warning(
                    "profile-optimize proposal eval failed", exc_info=True)

    async def handle_webhook(
        self,
        path: str,
        payload: dict,
        *,
        signature: Optional[str] = None,
    ) -> Optional[Any]:
        """Handle an incoming webhook trigger.

        AC-5.19: Webhook triggers execution, returns execution context.

        Args:
            path: The webhook URL path.
            payload: The incoming webhook payload.
            signature: Optional HMAC-SHA256 hex digest of the payload,
                computed with the schedule's ``webhook_secret``. Required
                when (and only when) the schedule has a secret configured
                (C2: unauthenticated webhook execution is rejected).

        Returns:
            The execution context, or ``None`` if the path is unknown or
            authentication failed.
        """
        schedule_id = self._webhook_routes.get(path)
        if not schedule_id:
            return None

        schedule = self._schedules.get(schedule_id)
        if not schedule:
            return None

        # C2: authenticate the webhook when a secret is configured.
        if not self._verify_webhook_signature(schedule, payload, signature):
            logger.warning(
                "Webhook on path %s rejected: missing or invalid signature",
                path,
            )
            return None

        # Merge webhook payload into initial vars. Note: caller-controlled
        # keys override schedule defaults by design (callers are
        # authenticated when a secret is set, and the workflow's own
        # variables are not security-sensitive in the no-secret case).
        merged_vars = {**schedule.initial_vars, **payload}

        workflow_def = self._workflows.get(schedule.workflow_id)
        if workflow_def is None:
            return None

        ctx = await self.executor.execute(
            workflow_def,
            initial_vars=merged_vars,
            triggered_by=f"webhook:{path}",
        )
        return ctx

    async def handle_event(
        self, event_type: str, payload: dict
    ) -> list[Any]:
        """Handle an event trigger.

        AC-5.18: Event triggers workflows listening for that event.
        """
        schedule_ids = self._event_listeners.get(event_type, [])
        if not schedule_ids:
            return []

        results = []
        for schedule_id in schedule_ids:
            schedule = self._schedules.get(schedule_id)
            if not schedule or not schedule.enabled:
                continue

            merged_vars = {**schedule.initial_vars, **payload}
            workflow_def = self._workflows.get(schedule.workflow_id)
            if workflow_def is None:
                continue

            ctx = await self.executor.execute(
                workflow_def,
                initial_vars=merged_vars,
                triggered_by=f"event:{event_type}",
            )
            results.append(ctx)

        return results

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def _persist_schedule(self, schedule: Schedule) -> None:
        """Write schedule to disk for crash recovery.

        The schedule id is validated (H7) so it cannot escape the storage
        directory via path traversal.
        """
        safe_id = _sanitize_id(schedule.id)
        filepath = self.storage_path / f"{safe_id}.json"
        filepath.write_text(
            json.dumps(schedule.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load_schedules(self) -> None:
        """Load all schedules from disk."""
        for filepath in self.storage_path.glob("*.json"):
            self._load_schedule_file(filepath)

    def _load_schedule_file(self, filepath: Path) -> None:
        """Load one persisted schedule from ``filepath`` (fail-open).

        Used both by :meth:`_load_schedules` at startup and by built-in
        job registration (wiki_job) to honor persisted user state before
        the scheduler loop starts.
        """
        try:
            data = json.loads(filepath.read_text(encoding="utf-8"))
            schedule = Schedule(
                id=data["id"],
                workflow_id=data["workflow_id"],
                trigger_type=data.get("trigger_type", "interval"),
                cron_expr=data.get("cron_expr", ""),
                interval_seconds=data.get("interval_seconds", 0),
                webhook_path=data.get("webhook_path", ""),
                event_type=data.get("event_type", ""),
                webhook_secret=data.get("webhook_secret", ""),
                model_id=data.get("model_id", ""),
                initial_vars=data.get("initial_vars", {}),
                enabled=data.get("enabled", True),
                last_run=datetime.fromisoformat(data["last_run"])
                if data.get("last_run") else None,
                next_run=datetime.fromisoformat(data["next_run"])
                if data.get("next_run") else None,
            )
            self._schedules[schedule.id] = schedule

            if schedule.webhook_path:
                self._webhook_routes[schedule.webhook_path] = (
                    schedule.id
                )
            if schedule.event_type:
                self._event_listeners.setdefault(
                    schedule.event_type, []
                ).append(schedule.id)

        except Exception as e:
            logger.warning(
                "Failed to load schedule from '%s': %s",
                filepath, e,
            )

    # ------------------------------------------------------------------ #
    # Properties
    # ------------------------------------------------------------------ #

    @property
    def is_running(self) -> bool:
        """Whether the scheduler loop is active."""
        return self._running

    @property
    def webhook_routes(self) -> dict[str, str]:
        """Return webhook path -> schedule_id mapping."""
        return dict(self._webhook_routes)

    @property
    def event_listeners(self) -> dict[str, list[str]]:
        """Return event_type -> [schedule_ids] mapping."""
        return dict(self._event_listeners)
