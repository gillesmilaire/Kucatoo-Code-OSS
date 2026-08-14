"""The built-in profile-loop job (Autopilot): workflow + weekly schedule.

Registers a ``profile-loop`` workflow and a DISABLED weekly schedule so the
loop CAN run unattended (enable the schedule + set autonomy to
``review_adopt``). The workflow's single SLEEP step is a STRUCTURAL
PLACEHOLDER only — both execution paths (the scheduled
``scheduler._trigger_workflow`` and the manual schedule trigger in
``api_schedules_run``) short-circuit it:

  - the scheduled path runs ``loop_runner.run_autopilot_real`` in a
    background thread (gated by the policy's autonomy — ``manual`` skips);
  - the manual schedule trigger refuses and points at "Run autopilot now".

The user-facing way to drive the loop is the "Run autopilot now" button
(``POST /api/loop/run``), which works in any autonomy mode and needs no
schedule.
"""

from __future__ import annotations

import logging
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

WORKFLOW_ID = "profile-loop"
DEFAULT_SCHEDULE_ID = "profile-loop-weekly"
WEEK_SECONDS = 7 * 24 * 3600


def register_profile_loop_job(scheduler) -> None:
    """Register the profile-loop workflow + a disabled weekly schedule.

    Idempotent: existing registrations (including a user-enabled or
    user-retimed schedule) are left alone."""
    scheduler = getattr(scheduler, "engine", scheduler)
    if WORKFLOW_ID not in scheduler._workflows:
        scheduler.register_workflow(WorkflowDefinition5(
            id=WORKFLOW_ID,
            name="Profile loop (autopilot)",
            description=(
                "Advance every in-scope model through the profile loop "
                "(baseline -> propose -> evaluate). Adoption stays human-"
                "gated. Execution is short-circuited to the autopilot "
                "engine; this placeholder step never runs."
            ),
            steps=[WFStep(
                id="placeholder",
                type=WFStepType.SLEEP,
                label="Structural placeholder (engine short-circuits this)",
                sleep_seconds=0,
            )],
            tags=["builtin", "profiles"],
            timeout_minutes=120,
        ))
        logger.info("Registered built-in workflow '%s'", WORKFLOW_ID)

    if DEFAULT_SCHEDULE_ID not in scheduler._schedules:
        persisted = (
            Path(scheduler.storage_path) / f"{DEFAULT_SCHEDULE_ID}.json")
        if persisted.exists():
            scheduler._load_schedule_file(persisted)
        else:
            scheduler.add_schedule(Schedule(
                id=DEFAULT_SCHEDULE_ID,
                workflow_id=WORKFLOW_ID,
                trigger_type=TriggerType.INTERVAL,
                interval_seconds=WEEK_SECONDS,
                enabled=False,
                last_run=datetime.now(),
            ))
            logger.info(
                "Registered schedule '%s' (disabled)", DEFAULT_SCHEDULE_ID)
