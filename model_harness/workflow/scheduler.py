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
import json
import logging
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
        """
        self._schedules[schedule.id] = schedule
        self._persist_schedule(schedule)

        # Register routes
        if schedule.trigger_type == TriggerType.WEBHOOK and schedule.webhook_path:
            self._webhook_routes[schedule.webhook_path] = schedule.id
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
        filepath = self.storage_path / f"{schedule_id}.json"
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
            for schedule in list(self._schedules.values()):
                if not schedule.enabled:
                    continue
                if self._should_run(schedule, now):
                    schedule.last_run = now
                    schedule.next_run = self._compute_next_run(schedule)
                    self._persist_schedule(schedule)
                    asyncio.create_task(
                        self._trigger_workflow(schedule)
                    )
            await asyncio.sleep(1)  # Check every second (AC-5.17: <1s drift)

    async def stop(self) -> None:
        """Stop the scheduler loop."""
        self._running = False
        logger.info("Scheduler stopped")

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

        ctx = await self.executor.execute(
            workflow_def,
            initial_vars=dict(schedule.initial_vars),
            triggered_by=f"schedule:{schedule.id}",
        )
        logger.info(
            "Scheduled workflow '%s' executed: status=%s, exec=%s",
            schedule.workflow_id,
            ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status),
            ctx.execution_id,
        )

    async def handle_webhook(
        self, path: str, payload: dict
    ) -> Optional[Any]:
        """Handle an incoming webhook trigger.

        AC-5.19: Webhook triggers execution, returns execution context.
        """
        schedule_id = self._webhook_routes.get(path)
        if not schedule_id:
            return None

        schedule = self._schedules.get(schedule_id)
        if not schedule:
            return None

        # Merge webhook payload into initial vars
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
        """Write schedule to disk for crash recovery."""
        filepath = self.storage_path / f"{schedule.id}.json"
        filepath.write_text(
            json.dumps(schedule.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load_schedules(self) -> None:
        """Load all schedules from disk."""
        for filepath in self.storage_path.glob("*.json"):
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
