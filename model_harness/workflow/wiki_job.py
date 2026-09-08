"""The built-in wiki-update job: workflow definition + default schedule.

Registered at harness construction (idempotent): one AGENT step that runs
the wiki-update prompt from ``docs/wiki/wiki-update-prompt.md`` (the file
stays the source of truth for the procedure), plus a default weekly
interval schedule so the wiki freshens itself without manual runs.

Scheduling note: the engine's cron matcher is intentionally minimal, so
this uses INTERVAL triggers (seconds), not cron expressions.
"""

from __future__ import annotations

import json
import logging
import subprocess
from datetime import datetime
from pathlib import Path

from model_harness.workflow.dtos import (
    Schedule,
    TriggerType,
    WFStep,
    WFStepType,
    WorkflowDefinition5,
)

logger = logging.getLogger(__name__)

WORKFLOW_ID = "wiki-update"
DEFAULT_SCHEDULE_ID = "wiki-update-weekly"
WEEK_SECONDS = 7 * 24 * 3600

_FALLBACK_GOAL = (
    "Update the technical wiki in docs/wiki to match the current code, "
    "following docs/wiki/.wiki-state.json and scripts/wiki_tables.py. "
    "See docs/wiki/wiki-update-prompt.md for the full procedure."
)


def _goal_text() -> str:
    try:
        text = (Path(__file__).resolve().parents[2]
                / "docs" / "wiki" / "wiki-update-prompt.md") \
            .read_text(encoding="utf-8")
        # The file's intro comment addresses a human operator; the numbered
        # procedure is the actual goal.
        marker = "---"
        if marker in text:
            return text.split(marker, 1)[1].strip() or text.strip()
        return text.strip()
    except OSError:
        return _FALLBACK_GOAL


def register_wiki_update_job(scheduler) -> None:
    """Register the wiki-update workflow and a default weekly schedule.

    Idempotent: existing registrations (including a user-disabled or
    user-retimed schedule) are left alone. Accepts either the engine or
    the WorkflowScheduler facade wrapping it.
    """
    scheduler = getattr(scheduler, "engine", scheduler)
    if WORKFLOW_ID not in scheduler._workflows:
        scheduler.register_workflow(WorkflowDefinition5(
            id=WORKFLOW_ID,
            name="Wiki update",
            description="Diff-driven refresh of docs/wiki against the code.",
            steps=[WFStep(
                id="update",
                type=WFStepType.AGENT,
                label="Update docs/wiki from git diff",
                agent_type="react",
                goal_template=_goal_text(),
                timeout_sec=1800,
            )],
            tags=["builtin", "wiki"],
            timeout_minutes=45,
        ))
        logger.info("Registered built-in workflow '%s'", WORKFLOW_ID)

    if DEFAULT_SCHEDULE_ID not in scheduler._schedules:
        persisted = (
            Path(scheduler.storage_path) / f"{DEFAULT_SCHEDULE_ID}.json")
        if persisted.exists():
            # Persisted user state (retime/disable/last_run) wins. Load it
            # now — registration runs before the engine's start() loads
            # schedules — instead of clobbering the file with a fresh
            # default via add_schedule().
            scheduler._load_schedule_file(persisted)
        else:
            # Fresh seed: set last_run to now so the first run fires one
            # full interval from boot, not on the first scheduler tick
            # (_should_run fires any INTERVAL schedule with last_run None).
            scheduler.add_schedule(Schedule(
                id=DEFAULT_SCHEDULE_ID,
                workflow_id=WORKFLOW_ID,
                trigger_type=TriggerType.INTERVAL,
                interval_seconds=WEEK_SECONDS,
                enabled=True,
                last_run=datetime.now(),
            ))
            logger.info(
                "Registered default schedule '%s' (weekly)",
                DEFAULT_SCHEDULE_ID)


_REPO_ROOT = Path(__file__).resolve().parents[2]

_DIFF_LIMIT = 50_000  # ~50 KB per section body


def _truncate(text: str) -> str:
    if len(text) > _DIFF_LIMIT:
        return text[:_DIFF_LIMIT] + "\n... (truncated)"
    return text


def write_update_diff(execution_id: str = "", _root: Path | None = None) -> Path | None:
    """Write a two-section diff file after a wiki-update run.

    Mechanical (not LLM-driven): captures both the committed drift since
    the wiki's recorded commit (no path filter — code changes are the
    point) AND the uncommitted working-tree changes the run just made
    (tracked diffs plus an untracked-files listing, excluding the
    self-referential docs/wiki/history/). Also advances
    ``docs/wiki/.wiki-state.json`` to the current HEAD — the writer owns
    that file now, not the agent. Returns None (and writes no file) when
    both sections are empty. Fail-open: git errors yield empty strings,
    never exceptions. ``_root`` overrides the repo root (tests).
    """
    root = _root or _REPO_ROOT
    state = {}
    try:
        state = json.loads(
            (root / "docs" / "wiki" / ".wiki-state.json")
            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    last = state.get("last_commit") or ""

    def _git(args: list[str]) -> str:
        try:
            out = subprocess.run(
                ["git", "-C", str(root)] + args,
                capture_output=True, text=True, timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        # Non-zero exit (bad sha, not a repo, …) is empty output, not an
        # error message to embed in the diff file.
        return out.stdout if out.returncode == 0 else ""

    committed = _git(["diff", f"{last}..HEAD"]) if last else ""
    working = _git(["diff", "HEAD"])
    # Untracked files (the wiki itself is untracked), minus the history
    # dir this very file is written into — kept verbatim ("?? <path>").
    untracked = []
    for line in _git(["status", "--porcelain"]).splitlines():
        if not line.startswith("?? "):
            continue
        path = line[3:].strip().strip('"')
        if path == "docs/wiki/history" or \
                path.startswith("docs/wiki/history/"):
            continue
        untracked.append(line)
    working_text = "\n".join(
        part for part in (working.strip(), "\n".join(untracked)) if part)

    committed_body = _truncate(committed.strip())
    working_body = _truncate(working_text)

    # The writer (not the agent) advances the wiki state to HEAD after
    # computing the diff, so the next run diffs against this point.
    head = _git(["rev-parse", "HEAD"]).strip()
    if head:
        try:
            state_path = root / "docs" / "wiki" / ".wiki-state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps({
                    "last_commit": head,
                    "updated": datetime.now().strftime("%Y-%m-%d"),
                }, indent=2) + "\n",
                encoding="utf-8")
        except OSError:
            pass

    if not committed_body and not working_body:
        logger.info("wiki-update diff skipped: no changes to record")
        return None

    hist = root / "docs" / "wiki" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = "-" + execution_id[:8] if execution_id else ""
    path = hist / f"{stamp}-wiki-update{suffix}.diff"
    body = [
        f"# wiki-update diff — {stamp}"
        + (f" (execution {execution_id})" if execution_id else ""),
        "",
        f"## Committed since last wiki refresh ({(last[:7] or 'unknown')}..HEAD)",
        "",
        committed_body or "(none)",
        "",
        "## Working-tree changes (uncommitted, incl. this run)",
        "",
        working_body or "(none)",
        "",
    ]
    path.write_text("\n".join(body), encoding="utf-8")
    logger.info("wiki-update diff written: %s", path)
    return path
