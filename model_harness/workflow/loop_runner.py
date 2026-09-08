"""
Real-runner wiring for the autopilot engine.

``run_autopilot_real`` composes the proven machinery (the deterministic
``_loop_status_cards`` state machine, the eval subprocess, the
profile-optimize job, the proposal evaluator) behind the pure engine in
``loop_engine.run_autopilot_once``. It is the single function both entry
points call:

  - manual:  ``POST /api/loop/run`` (web/routes_scheduler.py) — runs it in
    a background thread and tracks it in the ``_LOOP_RUNS`` registry.
  - scheduled: the ``profile-loop`` schedule (scheduler._trigger_workflow
    special-case) — runs it in a background thread; the summary artifact
    is the record.

Both run it in a DEDICATED thread so the optimize runner may use
``asyncio.run`` to await the executor without nesting event loops.

Adoption stays human-gated: there is no adopt runner here — the engine
stops at ``ready_to_adopt`` and this module never calls the adopt route.
After each cycle a summary artifact is written next to the proposals.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path

from model_harness.workflow import loop_engine, loop_policy

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_PROPOSALS_DIR = _REPO_ROOT / "docs" / "plan" / "profile-proposals"
_DEFAULT_SUITE_PATH = (
    _REPO_ROOT / "model_harness" / "evals" / "suites" / "flash_opt_suite.json"
)


def _make_status_fn(data_dir, proposals_dir, suite_path):
    """Per-model card via the deterministic state machine (lazy import —
    it lives in the web layer; we pass our own paths so it never depends
    on that module's constants)."""
    from model_harness.web.routes_scheduler import _loop_status_cards

    def status_fn(model):
        cards = _loop_status_cards(
            [model], data_dir, proposals_dir, suite_path)
        if cards:
            return cards[0]
        # No evidence at all — the engine's first action is run_baseline.
        return {"model": model, "stage": "unprofiled",
                "next_action": {"kind": "run_baseline", "label": "",
                                "reason": ""}}

    return status_fn


def _run_baseline(data_dir, suite_path, model, run_cap):
    """Visible-split baseline on the subject's current profile. run_evals.py
    saves the report to ``<DATA_DIR>/eval_runs/`` (read back by
    ``_scan_baselines``), so this advances the state machine."""
    from model_harness.core import profiles
    from model_harness.evals import budget
    from model_harness.evals.proposal_eval import run_suite_subprocess

    suite_path = Path(suite_path)
    try:
        tasks = json.loads(suite_path.read_text("utf-8")).get("tasks") or []
        n_tasks = (sum(1 for t in tasks
                       if t.get("split", "visible") == "visible")
                   or len(tasks) or 1)
    except Exception:
        n_tasks = 1
    est = budget.estimate_run(model, f"suite:{suite_path.name}", n_tasks)
    if run_cap and run_cap > 0 and est["cost_usd"] > run_cap:
        return {"ok": False, "skipped": "budget",
                "detail": f"est ${est['cost_usd']:.2f} > run_cap "
                          f"${run_cap:.2f}"}
    try:
        report = run_suite_subprocess(
            suite_path, model, profiles.profiles_dir(), split="visible")
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    return {"ok": True, "cost_usd": est["cost_usd"],
            "detail": f"baseline pass_rate={report.get('pass_rate')}"}


def _run_profile_optimize(scheduler, data_dir, model, optimizer_model):
    """Drive the profile-optimize job for one subject (diagnose → agent →
    write proposal → auto-evaluate). Mirrors the manual run path in
    ``api_schedules_run``. Runs in a dedicated thread, so ``asyncio.run``
    is safe here."""
    from model_harness.workflow.job_runs import build_record, record_job_run
    from model_harness.workflow.profile_job import (
        maybe_evaluate_proposal,
        prepare_run_vars,
        write_proposal_from_output,
    )

    sid = "profile-optimize-manual"
    schedule = scheduler._schedules.get(sid)
    workflow = scheduler._workflows.get("profile-optimize")
    if schedule is None or workflow is None:
        return {"ok": False,
                "error": "profile-optimize job not registered"}
    try:
        initial_vars = dict(schedule.initial_vars)
        initial_vars["subject_model_id"] = model
        if optimizer_model:
            initial_vars["model_id"] = optimizer_model
        initial_vars["auto_evaluate"] = "1"  # autopilot wants the eval
        initial_vars = prepare_run_vars(data_dir, initial_vars)
        ctx = asyncio.run(scheduler.executor.execute(
            workflow, initial_vars=initial_vars,
            triggered_by=f"autopilot:{sid}"))
        status = (ctx.status.value if hasattr(ctx.status, "value")
                  else str(ctx.status))
        try:
            record_job_run(ctx, schedule_id=sid,
                           initial_vars=initial_vars, data_dir=data_dir)
        except Exception:
            logger.warning("autopilot optimize cost record failed",
                           exc_info=True)
        written = None
        if status == "completed":
            step_out = (getattr(ctx, "step_results", {}) or {}).get(
                "propose", {})
            written = write_proposal_from_output(
                initial_vars,
                step_out.get("output_full") or step_out.get("output"))
            maybe_evaluate_proposal(initial_vars)
        cost = None
        try:
            cost = build_record(
                ctx, schedule_id=sid, initial_vars=initial_vars
            ).get("cost_usd")
        except Exception:
            pass
        detail = f"profile-optimize status={status}"
        if status == "completed":
            detail += (f", proposal={Path(written).name}" if written
                       else ", NO parseable proposal (error artifact)")
        return {"ok": status == "completed", "cost_usd": cost,
                "detail": detail}
    except Exception as exc:
        logger.warning("autopilot optimize failed for %s", model,
                       exc_info=True)
        return {"ok": False, "error": str(exc)[:200]}


def _evaluate_patch(proposals_dir, suite_path, model, patch, reps, run_cap):
    """Re-evaluate the pending patch (visible split, current vs candidate).
    Writes the ``.eval.json`` the verdict is read from."""
    from model_harness.evals.proposal_eval import (
        DEFAULT_BUDGET_USD,
        evaluate_proposal,
    )

    if not patch:
        return {"ok": False, "error": "no pending patch"}
    patch_path = Path(proposals_dir) / patch
    if not patch_path.is_file():
        return {"ok": False, "error": f"patch missing: {patch}"}
    # run_cap is per-step; an eval is 2 arms x reps passes, so allow up to
    # run_cap per pass (a 0/unset cap falls back to the eval default).
    budget_usd = (run_cap * 2 * reps
                  if (run_cap and run_cap > 0) else DEFAULT_BUDGET_USD)
    try:
        comparison = evaluate_proposal(
            patch_path, model, suite_path=Path(suite_path),
            budget_usd=budget_usd, repetitions=reps)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    if comparison.get("skipped"):
        return {"ok": False, "skipped": comparison["skipped"],
                "detail": "eval budget gate"}
    est = (comparison.get("budget") or {}).get("estimate_one_pass") or {}
    cost = (est.get("cost_usd") or 0) * 2 * reps
    return {"ok": True, "cost_usd": round(cost, 6),
            "detail": f"eval deltas={comparison.get('deltas')}"}


def _count_new_low_traces(data_dir, proposals_dir, model) -> int:
    """Phase 3 evidence counter: low-scored trace-analysis records for
    ``model`` that landed AFTER its newest proposal artifact (all of them
    when the model has no proposal yet). Mirrors diagnosis.py's reader +
    LOW_SCORE_THRESHOLD; fail-open (0) on any read error."""
    from model_harness.evals.diagnosis import (
        LOW_SCORE_THRESHOLD,
        _parse_ts,
        _read_analysis_records,
    )

    try:
        since = None
        proposals_dir = Path(proposals_dir)
        if proposals_dir.is_dir():
            stamps = sorted(
                p.name.split("-", 1)[0]
                for p in proposals_dir.iterdir()
                if p.is_file() and "-" in p.name
                and p.name.split("-", 1)[1].rsplit(".", 1)[0] == model
            )
            if stamps:
                since = datetime.strptime(stamps[-1], "%Y%m%d_%H%M%S")
        count = 0
        for rec in _read_analysis_records(Path(data_dir)):
            if rec.get("model") != model:
                continue
            scores = rec.get("scores") or {}
            if not any(isinstance(v, (int, float))
                       and v < LOW_SCORE_THRESHOLD
                       for v in scores.values()):
                continue
            ts = _parse_ts(rec.get("ts"))
            if since is not None and ts is not None and ts < since:
                continue
            count += 1
        return count
    except Exception:
        logger.warning("new-low-traces count failed for %s", model,
                       exc_info=True)
        return 0


def run_autopilot_real(
    *,
    scheduler,
    data_dir,
    policy=None,
    proposals_dir=None,
    suite_path=None,
    models=None,
    now=None,
    stagger: bool = False,
) -> list[dict]:
    """Run one autopilot cycle with the real runners and write the summary
    artifacts. ``stagger=True`` (scheduled cycles) applies the per-model
    ``interval_weeks`` week slots. Returns the per-model result list."""
    from model_harness.workflow import job_runs as jr

    now = now or datetime.now()
    data_dir = str(data_dir)
    proposals_dir = proposals_dir or _DEFAULT_PROPOSALS_DIR
    suite_path = suite_path or _DEFAULT_SUITE_PATH
    policy = policy or loop_policy.load_policy(data_dir, models=models)

    def load_runs_fn():
        return jr.load_job_runs(data_dir)

    results = loop_engine.run_autopilot_once(
        policy=policy,
        status_fn=_make_status_fn(data_dir, proposals_dir, suite_path),
        run_baseline_fn=lambda m, cap: _run_baseline(
            data_dir, suite_path, m, cap),
        run_profile_optimize_fn=lambda m, opt: _run_profile_optimize(
            scheduler, data_dir, m, opt),
        evaluate_fn=lambda patch, m, reps, cap: _evaluate_patch(
            proposals_dir, suite_path, m, patch, reps, cap),
        load_runs_fn=load_runs_fn,
        evidence_fn=lambda m: _count_new_low_traces(
            data_dir, proposals_dir, m),
        now=now,
        stagger=stagger,
    )
    _write_summary(proposals_dir, results, now)
    return results


def _write_summary(proposals_dir, results, now) -> None:
    """One summary per cycle: human-readable ``<stamp>-autopilot.md`` plus
    machine-readable ``<stamp>-autopilot.json`` (the Loop history table
    reads the JSON). Fail-open — a summary error never fails the cycle."""
    try:
        stamp = now.strftime("%Y%m%d_%H%M%S")
        base = Path(proposals_dir) / f"{stamp}-autopilot"
        base.parent.mkdir(parents=True, exist_ok=True)
        cost = round(sum(r.get("cost_usd") or 0 for r in results), 6)
        base.with_suffix(".json").write_text(
            json.dumps({
                "stamp": stamp,
                "started": now.isoformat(timespec="seconds"),
                "cost_usd": cost,
                "results": results,
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        lines = [
            f"# Autopilot cycle — {stamp}",
            "",
            f"**Started:** {now.isoformat(timespec='seconds')}  ",
            f"**Models:** {len(results)}  ",
            f"**Spend this cycle:** ${cost:.2f}",
            "",
            "| Model | Outcome | Steps | Cost | Next |",
            "|---|---|---|---|---|",
        ]
        for r in results:
            steps = ", ".join(a["action"] for a in r.get("actions", [])) or "—"
            lines.append(
                f"| {r['model']} | {r['outcome']} | {steps} | "
                f"${r.get('cost_usd') or 0:.2f} | {r.get('next') or '—'} |"
            )
        lines.append("")
        lines.append("Adoption is always a human click — `ready_to_adopt` "
                     "means a patch passed the gates and is waiting on the "
                     "Jobs page Adopt button.")
        base.with_suffix(".md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        logger.warning("autopilot summary write failed", exc_info=True)
