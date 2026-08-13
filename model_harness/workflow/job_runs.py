"""
Per-job-run cost tracking: JSONL run log + rolling-period subtotals.

Every finished workflow execution — scheduled
(``scheduler._trigger_workflow``) or manual
(``POST /api/schedules/<sid>/run``) — appends one record to
``<DATA_DIR>/job_runs.jsonl``. Recording is fail-open: a logging error
must never fail a run.

Record shape::

    ts            run start (ISO, local-naive — matches
                  WorkflowContext.started_at)
    execution_id  workflow execution id
    workflow_id   workflow definition id
    schedule_id   schedule id, or None for ad-hoc runs
    triggered_by  e.g. "schedule:<sid>" / "manual:<sid>"
    status        completed / failed / ...
    duration_s    wall-clock seconds (None when not both timestamps set)
    model_id      resolved model actually used (the agent result's
                  ``model_used``, else the step/vars model_id; "" when the
                  run had no agent step and no model override)
    workspace     active workspace basename (omitted when unknown)
    tokens        {"prompt", "completion", "total"} summed over the run's
                  agent steps, or None when agent results carry no usage
    cost_usd      tokens x the model's ProviderConfig cost_per_1k rates
                  (exact prompt/completion split when known, 50/50
                  input/output blend of the total otherwise — the same
                  assumption as evals/budget.py). None when tokens are
                  unknown; never invented.

Periods (``day``/``week``/``month``/``year``) are ROLLING windows ending
now: 24h / 7d / 30d / 365d. ``all`` matches every record.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from model_harness.evals.budget import _config_cost_rates

logger = logging.getLogger(__name__)

_LOG_FILENAME = "job_runs.jsonl"

# Rolling windows ending now (see module docstring).
PERIOD_WINDOWS = {
    "day": timedelta(hours=24),
    "week": timedelta(days=7),
    "month": timedelta(days=30),
    "year": timedelta(days=365),
}
PERIODS = ("day", "week", "month", "year", "all")


def job_runs_path(data_dir=None) -> Path:
    """``<DATA_DIR>/job_runs.jsonl``.

    Resolution mirrors evals/budget.py (``DATA_DIR`` / ``HARNESS_DATA_DIR``
    env vars, default ``data/``); callers that know the data dir (the
    scheduler's ``storage_path`` parent) pass it explicitly.
    """
    if data_dir:
        base = Path(data_dir)
    else:
        base = Path(
            os.environ.get("DATA_DIR")
            or os.environ.get("HARNESS_DATA_DIR")
            or "data"
        )
    return base / _LOG_FILENAME


def sum_agent_step_tokens(result) -> Optional[dict]:
    """Per-run token usage summed over an agent run's own steps.

    Same source as routes_query.py's done-event accounting: the steps'
    ``token_usage`` dicts (``prompt_tokens`` / ``completion_tokens`` /
    ``total_tokens``). Deliberately NOT ``agent.state.total_tokens``,
    which is a LIFETIME cumulative counter for reused agent instances.
    Returns None when the run reports no usage (total <= 0).
    """
    steps = getattr(result, "steps", None) or []
    prompt = completion = total = 0
    for step in steps:
        tu = getattr(step, "token_usage", None)
        if tu is None and isinstance(step, dict):
            tu = step.get("token_usage")
        if not isinstance(tu, dict):
            continue
        prompt += int(tu.get("prompt_tokens", 0) or 0)
        completion += int(tu.get("completion_tokens", 0) or 0)
        total += int(tu.get("total_tokens", 0) or 0)
    if total <= 0:
        return None
    return {"prompt": prompt, "completion": completion, "total": total}


def _sum_run_tokens(step_results: dict) -> Optional[dict]:
    """Sum the per-agent-step ``tokens`` dicts stored in step_results."""
    prompt = completion = total = 0
    found = False
    for res in (step_results or {}).values():
        if not isinstance(res, dict):
            continue
        tok = res.get("tokens")
        if not isinstance(tok, dict):
            continue
        found = True
        prompt += int(tok.get("prompt", 0) or 0)
        completion += int(tok.get("completion", 0) or 0)
        total += int(tok.get("total", 0) or 0)
    if not found or total <= 0:
        return None
    return {"prompt": prompt, "completion": completion, "total": total}


def _resolve_model_id(step_results: dict, variables: dict) -> str:
    """The resolved model actually used by the run's first agent step.

    Agent step results carry ``model_used`` (the agent's resolved model);
    otherwise fall back to the run's model_id variable (schedule override).
    "" when neither exists (workflow with no agent step and no override).
    """
    for res in (step_results or {}).values():
        if isinstance(res, dict) and res.get("model_used"):
            return str(res["model_used"])
    return str(variables.get("model_id") or "")


def _estimate_cost(tokens: Optional[dict], model_id: str) -> Optional[float]:
    """tokens x the model's ProviderConfig cost_per_1k rates.

    Exact prompt/completion split when both are known; a 50/50
    input/output blend of the total otherwise (same assumption as
    evals/budget.py, whose rate lookup — with the ProviderConfig default
    rates as fallback for unlisted models — is reused here). None when
    tokens are unknown.
    """
    if not tokens or not model_id:
        return None
    total = int(tokens.get("total", 0) or 0)
    if total <= 0:
        return None
    try:
        rate_in, rate_out = _config_cost_rates(model_id)
    except Exception:  # pragma: no cover - defensive; rates are cosmetic
        return None
    prompt = int(tokens.get("prompt", 0) or 0)
    completion = int(tokens.get("completion", 0) or 0)
    if prompt > 0 and completion > 0:
        cost = prompt / 1000.0 * rate_in + completion / 1000.0 * rate_out
    else:
        cost = total / 1000.0 * (rate_in + rate_out) / 2.0
    return round(cost, 6)


def _active_workspace_name() -> str:
    """Active workspace basename, fail-open ("" when unknown)."""
    try:
        from model_harness.tools.ported import common as ported_common

        root = ported_common.get_workspace_root()
        return Path(root).name if root else ""
    except Exception:
        return ""


def build_record(
    ctx,
    *,
    schedule_id: Optional[str] = None,
    initial_vars: Optional[dict] = None,
    workspace: Optional[str] = None,
) -> dict:
    """Build the JSONL record for one finished execution context."""
    started = getattr(ctx, "started_at", None)
    completed = getattr(ctx, "completed_at", None)
    status = getattr(ctx, "status", "")
    status = status.value if hasattr(status, "value") else str(status)
    duration = None
    if started is not None and completed is not None:
        duration = round((completed - started).total_seconds(), 3)

    step_results = getattr(ctx, "step_results", {}) or {}
    variables = dict(initial_vars or {})
    variables.update(getattr(ctx, "variables", {}) or {})
    tokens = _sum_run_tokens(step_results)
    model_id = _resolve_model_id(step_results, variables)

    record = {
        "ts": (
            started.isoformat(timespec="seconds")
            if started is not None
            else datetime.now().isoformat(timespec="seconds")
        ),
        "execution_id": getattr(ctx, "execution_id", ""),
        "workflow_id": getattr(ctx, "workflow_id", ""),
        "schedule_id": schedule_id,
        "triggered_by": getattr(ctx, "triggered_by", ""),
        "status": status,
        "duration_s": duration,
        "model_id": model_id,
        "tokens": tokens,
        "cost_usd": _estimate_cost(tokens, model_id),
    }
    # profile-optimize runs: keep the artifact-link fields so historical
    # executions (merged from this log after a restart) can still point
    # at their proposal/patch/eval files.
    if record["workflow_id"] == "profile-optimize":
        record["stamp"] = variables.get("stamp")
        record["subject_model_id"] = variables.get("subject_model_id")
    ws = workspace if workspace is not None else _active_workspace_name()
    if ws:
        record["workspace"] = ws
    return record


def record_job_run(
    ctx,
    *,
    schedule_id: Optional[str] = None,
    initial_vars: Optional[dict] = None,
    data_dir=None,
    workspace: Optional[str] = None,
) -> Optional[dict]:
    """Append one record for ``ctx`` to the job-runs log. NEVER raises —
    cost tracking must not fail a run. Returns the record (or None)."""
    try:
        record = build_record(
            ctx,
            schedule_id=schedule_id,
            initial_vars=initial_vars,
            workspace=workspace,
        )
        path = job_runs_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record
    except Exception:
        logger.warning("job-run cost record failed", exc_info=True)
        return None


def record_eval_arms(stamp: str, subject: str, comparison: dict,
                     schedule_id: Optional[str] = None,
                     data_dir=None) -> Optional[dict]:
    """Append a cost record for a profile-optimize auto-evaluation.

    The workflow run's own record only counts the OPTIMIZER's tokens —
    the subject model's two eval-suite arms run in a subprocess and
    would otherwise be invisible in the Run costs table. ``comparison``
    is the evaluate_proposal() result; skips silently (returns None)
    when the eval was skipped/errored or tokens are unknown. NEVER
    raises."""
    try:
        baseline = comparison.get("baseline") or {}
        candidate = comparison.get("candidate") or {}
        reps = int(comparison.get("repetitions") or 1)
        # arm metrics are per-pass means when repetitions > 1
        total = reps * (int(baseline.get("total_tokens") or 0) + int(
            candidate.get("total_tokens") or 0))
        if total <= 0:
            return None
        tokens = {"prompt": 0, "completion": 0, "total": total}
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "execution_id": f"eval-{stamp}",
            "workflow_id": "profile-optimize:eval",
            "schedule_id": schedule_id,
            "triggered_by": "auto-evaluate",
            "status": "completed",
            "duration_s": None,
            "model_id": subject,
            "tokens": tokens,
            "cost_usd": _estimate_cost(tokens, subject),
            # artifact-link fields so the executions table can point this
            # row at the run's proposal/patch/eval files
            "stamp": stamp,
            "subject_model_id": subject,
        }
        path = job_runs_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record
    except Exception:
        logger.warning("eval-arms cost record failed", exc_info=True)
        return None


def load_job_runs(data_dir=None) -> list[dict]:
    """All records, newest-first. Fail-open: a missing file reads as
    empty and corrupt lines are skipped."""
    path = job_runs_path(data_dir)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    runs = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue  # tolerate corrupt lines
        if isinstance(rec, dict):
            runs.append(rec)
    # ISO-8601 timestamps sort lexicographically.
    runs.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    return runs


def delete_job_run(execution_id: str, data_dir=None) -> bool:
    """Remove every record with ``execution_id`` from the log (rewrite
    without it). Returns False when nothing matched (route -> 404).
    This only edits the cost-log table — artifacts on disk stay."""
    if not execution_id:
        return False
    path = job_runs_path(data_dir)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    kept, removed = [], 0
    for line in lines:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            kept.append(line)  # tolerate corrupt lines (same as load)
            continue
        if isinstance(rec, dict) and rec.get("execution_id") == execution_id:
            removed += 1
        else:
            kept.append(line)
    if not removed:
        return False
    path.write_text("\n".join(kept) + ("\n" if kept else ""),
                    encoding="utf-8")
    return True


def _parse_ts(rec: dict) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(rec.get("ts") or ""))
    except ValueError:
        return None


def filter_period(
    runs: list[dict], period: str, now: Optional[datetime] = None
) -> list[dict]:
    """Records within the rolling ``period`` window ending ``now``."""
    window = PERIOD_WINDOWS.get(period)
    if window is None:
        return list(runs)
    now = now or datetime.now()
    cutoff = now - window
    out = []
    for rec in runs:
        ts = _parse_ts(rec)
        if ts is not None and ts >= cutoff:
            out.append(rec)
    return out


def subtotals(runs: list[dict], now: Optional[datetime] = None) -> dict:
    """{day/week/month/year/all: {runs, tokens, cost_usd}} over the
    rolling windows ending ``now``. Tokens/costs sum the known values
    (records with null tokens/cost contribute runs only)."""
    now = now or datetime.now()
    out = {}
    for period in PERIODS:
        group = list(runs) if period == "all" else filter_period(
            runs, period, now)
        tokens = 0
        cost = 0.0
        for rec in group:
            tok = rec.get("tokens")
            if isinstance(tok, dict):
                tokens += int(tok.get("total", 0) or 0)
            c = rec.get("cost_usd")
            if isinstance(c, (int, float)):
                cost += c
        out[period] = {
            "runs": len(group),
            "tokens": tokens,
            "cost_usd": round(cost, 6),
        }
    return out
