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

Human applies proposals manually — this job never adopts or auto-applies
anything (that is Stage C).

Optional auto-evaluation (OFF by default): when the workflow var
``auto_evaluate`` is truthy — set per schedule via the schedule's
``initial_vars`` (both trigger paths merge it into the run vars), or
operator-wide via the ``PROFILE_OPTIMIZE_AUTO_EVALUATE=1`` env var — a
post-step hook (``maybe_evaluate_proposal()``) runs the visible-split
eval suite twice (current profile vs the proposed patch on a temp copy)
and writes ``<stamp>-<model>.eval.json`` next to the proposal. The cost
cap is the workflow var ``eval_budget_usd`` (default $1.00, env
``PROFILE_OPTIMIZE_EVAL_BUDGET_USD``). Evaluation never changes adoption:
it only informs the human reviewer, and its failures never fail the run.
"""

from __future__ import annotations

import json
import logging
import os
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


_TRUTHY = ("1", "true", "yes", "on")


def _is_truthy(value) -> bool:
    return str(value).strip().lower() in _TRUTHY


def maybe_evaluate_proposal(run_vars: dict | None) -> Path | None:
    """Optional post-step: auto-evaluate the proposal patch (Stage B).

    Runs only when the ``auto_evaluate`` toggle is on (run var wins over
    the ``PROFILE_OPTIMIZE_AUTO_EVALUATE`` env default) and the patch
    file exists and validates. Never fails the workflow run: any error is
    logged and recorded in the ``.eval.json`` artifact's ``error`` field.
    Returns the eval JSON path, or None when evaluation is skipped.
    """
    from model_harness.evals import proposal_eval

    run_vars = run_vars or {}
    toggle = run_vars.get(
        "auto_evaluate", os.environ.get("PROFILE_OPTIMIZE_AUTO_EVALUATE", ""))
    if not _is_truthy(toggle):
        return None

    patch_path = Path(run_vars.get("proposal_patch_path") or "")
    subject = run_vars.get("subject_model_id") or DEFAULT_SUBJECT_MODEL
    eval_path = patch_path.with_name(
        patch_path.name.replace(".patch.json", ".eval.json"))

    budget_raw = run_vars.get(
        "eval_budget_usd",
        os.environ.get("PROFILE_OPTIMIZE_EVAL_BUDGET_USD", ""))
    try:
        budget_usd = float(budget_raw) if str(budget_raw).strip() \
            else proposal_eval.DEFAULT_BUDGET_USD
    except (TypeError, ValueError):
        budget_usd = proposal_eval.DEFAULT_BUDGET_USD

    try:
        if not patch_path.is_file():
            raise proposal_eval.ProposalPatchError(
                f"patch file missing: {patch_path}")
        comparison = proposal_eval.evaluate_proposal(
            patch_path, subject, budget_usd=budget_usd)
    except Exception as e:
        logger.warning("profile-optimize proposal eval failed", exc_info=True)
        try:
            eval_path.write_text(
                json.dumps({
                    "subject_model_id": subject,
                    "patch": patch_path.name,
                    "error": f"{type(e).__name__}: {e}",
                }, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8")
        except OSError:
            pass
        return eval_path

    md_path = run_vars.get("proposal_md_path")
    if md_path:
        try:
            proposal_eval.append_comparison_md(md_path, comparison)
        except Exception:
            logger.warning("proposal eval md append failed", exc_info=True)
    return eval_path
