"""The built-in profile-optimize job: workflow definition + run prep.

Stage B of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md): one AGENT step
runs the optimizer prompt from ``docs/plan/profile-optimize-prompt.md``
(the file stays the source of truth for the procedure) and writes a
human-reviewed proposal bundle under ``docs/plan/profile-proposals/``.

The diagnosis the agent reads is computed deterministically in Python
BEFORE the agent step — never by the LLM: ``prepare_run_vars()`` runs
``evals.diagnosis.diagnose()``, writes ``<DATA_DIR>/diagnosis/
<stamp>-<model>.json``, and returns the workflow vars pointing at it.
Both trigger paths (scheduled runs in ``scheduler._trigger_workflow``
and manual runs in ``web/routes_scheduler``) call it before executing
the workflow, mirroring how the wiki job's mechanical diff writer is
hooked after the run.

Human applies proposals manually — this job never evaluates, adopts, or
auto-applies anything (that is Stage C).
"""

from __future__ import annotations

import json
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

WORKFLOW_ID = "profile-optimize"
DEFAULT_SCHEDULE_ID = "profile-optimize-manual"
DEFAULT_SUBJECT_MODEL = "deepseek-v4-flash"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PROMPT_PATH = _REPO_ROOT / "docs" / "plan" / "profile-optimize-prompt.md"
_PROPOSALS_DIR = _REPO_ROOT / "docs" / "plan" / "profile-proposals"

_FALLBACK_GOAL = (
    "Read the diagnosis JSON at {{ diagnosis_path }} and the current model "
    "profile for {{ subject_model_id }} under config/model_profiles/, then "
    "write a profile-change proposal bundle to "
    "docs/plan/profile-proposals/{{ stamp }}-{{ subject_model_id }}.md plus "
    "a machine-readable JSON patch next to it (.patch.json). See "
    "docs/plan/profile-optimize-prompt.md for the full procedure. Never "
    "invent evidence; cite only task ids and trace subjects from the "
    "diagnosis. Held-out eval tasks are off-limits."
)


def _goal_text() -> str:
    try:
        text = _PROMPT_PATH.read_text(encoding="utf-8")
        # Leading comment block addresses the human operator; the numbered
        # procedure after the --- marker is the actual goal (same
        # convention as the wiki-update prompt).
        marker = "---"
        if marker in text:
            return text.split(marker, 1)[1].strip() or text.strip()
        return text.strip()
    except OSError:
        return _FALLBACK_GOAL


def register_profile_optimize_job(scheduler) -> None:
    """Register the profile-optimize workflow and a manual schedule.

    Idempotent: existing registrations are left alone. Unlike the wiki
    job there is no recurring timer — Stage B runs are human-triggered —
    so the default schedule is registered DISABLED as a run handle (the
    schedules UI / API can only trigger schedules, not bare workflows).
    The schedule's ``model_id`` picks the optimizer model per run (left
    unset here → harness default); the *subject* model is a workflow var
    (``subject_model_id``, default deepseek-v4-flash).
    """
    scheduler = getattr(scheduler, "engine", scheduler)
    if WORKFLOW_ID not in scheduler._workflows:
        scheduler.register_workflow(WorkflowDefinition5(
            id=WORKFLOW_ID,
            name="Profile optimize",
            description=(
                "Diagnose recent failures for a subject model and write a "
                "human-reviewed model-profile change proposal."
            ),
            steps=[WFStep(
                id="propose",
                type=WFStepType.AGENT,
                label="Write profile-change proposal from diagnosis",
                agent_type="react",
                goal_template=_goal_text(),
                timeout_sec=1800,
            )],
            tags=["builtin", "profiles"],
            timeout_minutes=45,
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
                interval_seconds=7 * 24 * 3600,  # ignored while disabled
                enabled=False,
                last_run=datetime.now(),
            ))
            logger.info(
                "Registered manual schedule '%s' (disabled)",
                DEFAULT_SCHEDULE_ID)


def prepare_run_vars(data_dir, initial_vars: dict | None = None) -> dict:
    """Compute the diagnosis and return the workflow vars for one run.

    Deterministic pre-step: runs ``diagnose()`` for the subject model,
    persists it to ``<data_dir>/diagnosis/<stamp>-<model>.json``, and
    merges the paths the agent step needs into a copy of
    ``initial_vars``. Fail-open on write errors for the diagnosis file
    would hide evidence from the optimizer, so write failures raise —
    better a failed run than a proposal built on nothing.
    """
    from model_harness.evals.diagnosis import diagnose

    out = dict(initial_vars or {})
    subject = out.get("subject_model_id") or DEFAULT_SUBJECT_MODEL
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    diagnosis = diagnose(subject, data_dir)
    diag_dir = Path(data_dir) / "diagnosis"
    diag_dir.mkdir(parents=True, exist_ok=True)
    diag_path = diag_dir / f"{stamp}-{subject}.json"
    diag_path.write_text(
        json.dumps(diagnosis, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")

    _PROPOSALS_DIR.mkdir(parents=True, exist_ok=True)
    proposal_base = _PROPOSALS_DIR / f"{stamp}-{subject}"

    out.setdefault("subject_model_id", subject)
    out["stamp"] = stamp
    out["diagnosis_path"] = str(diag_path)
    out["profile_path"] = str(
        _REPO_ROOT / "config" / "model_profiles" / f"{subject}.json")
    out["proposal_md_path"] = str(proposal_base.with_suffix(".md"))
    out["proposal_patch_path"] = str(
        proposal_base.with_suffix(".patch.json"))
    return out
