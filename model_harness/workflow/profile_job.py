"""The built-in profile-optimize job: workflow definition + run prep.

Stage B of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md): one AGENT step
runs the optimizer prompt from ``docs/plan/profile-optimize-prompt.md``
(the file stays the source of truth for the procedure). The agent does
NOT write the proposal bundle itself — its file tools are scoped to the
active workspace, not this repo — it returns the proposal as marked
final output and the deterministic post-step
``write_proposal_from_output()`` writes the human-reviewed bundle under
``docs/plan/profile-proposals/`` (fail-closed: on parse failure an
``.error.md`` artifact is written instead of partial files).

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
import re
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

# Output markers the optimizer agent must wrap its final proposal in.
# The job agent's file tools are workspace-scoped to the *active
# workspace* (``active_workspace.json``), which is generally NOT this
# repo — agent write_file calls for the proposal paths get denied and
# the run "completes" with an empty proposals dir. So the agent never
# writes files: it returns the proposal as marked final output and the
# deterministic post-step ``write_proposal_from_output()`` persists it
# (same hook style as the diagnosis pre-step).
MD_BEGIN = "<!-- BEGIN PROPOSAL -->"
MD_END = "<!-- END PROPOSAL -->"

_FALLBACK_GOAL = (
    "You are the OPTIMIZER for subject model {{ subject_model_id }}. The "
    "diagnosis JSON is inlined below (it is also at {{ diagnosis_path }}, "
    "but your file tools cannot read it — use the inlined copy), followed "
    "by the current profile JSON. Compose a profile-change proposal. Do "
    "NOT write files yourself — end your reply with the full proposal "
    "markdown between the markers "
    + MD_BEGIN + " and " + MD_END + ", containing a fenced ```json patch "
    "block; a deterministic post-step writes it to "
    "docs/plan/profile-proposals/{{ stamp }}-{{ subject_model_id }}.md plus "
    "a machine-readable .patch.json next to it. Never invent evidence; "
    "cite only task ids and trace subjects from the diagnosis. Held-out "
    "eval tasks are off-limits.\n\n## Diagnosis JSON\n{{ diagnosis_json }}"
    "\n\n## Current profile\n{{ profile_json }}"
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
                max_steps=40,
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
    profile_path = _REPO_ROOT / "config" / "model_profiles" / f"{subject}.json"
    out["profile_path"] = str(profile_path)
    # The job agent's file tools are scoped to the active workspace (a
    # different project tree), so it CANNOT read either file from disk —
    # inline both documents into the goal template instead.
    diag_text = diag_path.read_text(encoding="utf-8")
    if len(diag_text) > 24000:  # keep the goal within prompt budgets
        diag_text = diag_text[:24000] + "\n... (truncated)\n"
    out["diagnosis_json"] = diag_text
    try:
        out["profile_json"] = profile_path.read_text(encoding="utf-8")
    except OSError:
        out["profile_json"] = (
            "(no profile file yet — harness defaults apply; "
            "your patch proposes version 1)")
    # NOTE: model ids contain dots (qwen3.8-max) — never use
    # Path.with_suffix() here; it would treat ".8-max" as an extension
    # and mangle the name. Plain string concatenation instead.
    out["proposal_md_path"] = str(proposal_base) + ".md"
    out["proposal_patch_path"] = str(proposal_base) + ".patch.json"
    return out


_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)


def write_proposal_from_output(run_vars: dict | None, output: str | None,
                               ) -> Path | None:
    """Deterministic post-step: persist the proposal bundle.

    The optimizer agent cannot reliably write the proposal files itself
    (its file tools are scoped to the active workspace, not this repo),
    so the prompt makes it RETURN the proposal as marked final output
    and this hook writes ``proposal_md_path`` / ``proposal_patch_path``
    (run vars set by :func:`prepare_run_vars`).

    Parse rules (fail-closed): the output must contain the full proposal
    markdown between ``MD_BEGIN`` / ``MD_END``, and that markdown must
    contain a fenced ```json block that parses as a JSON object. On any
    parse/validation failure NO proposal files are written; instead an
    error artifact ``<stamp>-<model>.error.md`` captures the raw output
    for debugging. Never raises — the workflow run stays green either
    way (same contract as the diagnosis pre-step is fail-hard, the
    writer post-step is fail-closed-to-artifact).

    Returns the patch path written, the error artifact path on parse
    failure, or None when there was nothing to do (files already
    present, or no paths in run_vars).
    """
    run_vars = run_vars or {}
    md_raw = run_vars.get("proposal_md_path")
    patch_raw = run_vars.get("proposal_patch_path")
    if not md_raw or not patch_raw:
        return None
    md_path = Path(md_raw)
    patch_path = Path(patch_raw)

    # Agent managed to persist the bundle itself (e.g. workspace root
    # happened to be this repo) — nothing to do.
    if patch_path.is_file() and md_path.is_file():
        return patch_path

    error_path = patch_path.with_name(
        patch_path.name.replace(".patch.json", ".error.md"))

    def _fail(reason: str) -> Path:
        logger.warning("profile-optimize proposal write failed: %s", reason)
        try:
            error_path.write_text(
                f"# profile-optimize proposal write FAILED\n\n"
                f"Reason: {reason}\n\n"
                f"## Raw agent output\n\n```text\n{(output or '')[:20000]}\n"
                f"```\n",
                encoding="utf-8")
        except OSError:
            logger.warning("could not write %s", error_path, exc_info=True)
        return error_path

    text = output or ""
    # The transcript can contain MULTIPLE marker pairs: the echoed goal
    # template itself shows a BEGIN/END example (with no real fence), and
    # the model may draft the proposal more than once. Scan every pair,
    # last-to-first, and take the first body with a parseable patch.
    pairs = []
    pos = 0
    while True:
        begin = text.find(MD_BEGIN, pos)
        if begin < 0:
            break
        end = text.find(MD_END, begin + len(MD_BEGIN))
        if end < 0:
            break
        pairs.append(text[begin + len(MD_BEGIN):end])
        pos = end + len(MD_END)
    if not pairs:
        if MD_BEGIN not in text or MD_END not in text:
            return _fail(
                f"output markers missing ({MD_BEGIN!r} / {MD_END!r})")
        return _fail("unbalanced output markers")

    body = None
    patch = None
    last_err = "no fenced ```json patch block in proposal body"
    for candidate in reversed(pairs):
        candidate = candidate.strip()
        if not candidate:
            continue
        match = _JSON_FENCE_RE.search(candidate)
        if match is None:
            continue
        try:
            parsed = json.loads(match.group(1))
        except json.JSONDecodeError as e:
            last_err = f"patch JSON does not parse: {e}"
            continue
        if not isinstance(parsed, dict):
            last_err = "patch JSON is not an object"
            continue
        body, patch = candidate, parsed
        break
    if body is None:
        return _fail(last_err)

    try:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(body + "\n", encoding="utf-8")
        patch_path.write_text(
            json.dumps(patch, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
    except OSError as e:
        return _fail(f"file write failed: {e}")
    error_path.unlink(missing_ok=True)  # clear a stale error artifact
    logger.info("profile-optimize proposal written: %s", patch_path)
    return patch_path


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

    # Repetitions per arm: single-run pass_rate swings of several tasks
    # are common, so the loop defaults to 2 (var/env overridable).
    reps_raw = run_vars.get(
        "eval_repetitions",
        os.environ.get("PROFILE_OPTIMIZE_EVAL_REPETITIONS", ""))
    try:
        repetitions = max(1, int(reps_raw)) if str(reps_raw).strip() else 2
    except (TypeError, ValueError):
        repetitions = 2

    try:
        if not patch_path.is_file():
            raise proposal_eval.ProposalPatchError(
                f"patch file missing: {patch_path}")
        comparison = proposal_eval.evaluate_proposal(
            patch_path, subject, budget_usd=budget_usd,
            repetitions=repetitions)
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
    # Cost bookkeeping: the workflow's job_runs record only counts the
    # optimizer's tokens — log the subject's two eval arms separately so
    # the Run costs table reflects the full spend. Fail-open by design.
    try:
        from model_harness.workflow import job_runs as _job_runs
        data_dir = None
        if run_vars.get("diagnosis_path"):
            data_dir = Path(run_vars["diagnosis_path"]).parent.parent
        _job_runs.record_eval_arms(
            str(run_vars.get("stamp") or ""), subject, comparison,
            schedule_id=run_vars.get("schedule_id"), data_dir=data_dir)
    except Exception:
        logger.warning("eval-arms cost record hook failed", exc_info=True)
    if md_path:
        try:
            proposal_eval.append_comparison_md(md_path, comparison)
        except Exception:
            logger.warning("proposal eval md append failed", exc_info=True)
    return eval_path
