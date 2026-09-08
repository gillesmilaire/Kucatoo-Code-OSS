"""
Autopilot engine: advance every in-scope model through the profile loop.

Pure orchestration — all side effects (running a baseline, launching the
optimizer, evaluating a patch) live behind injected callables, so the
engine is fully testable offline with fake runners
(see ``tests/test_loop_engine.py``). The route layer
(``POST /api/loop/run``) wires the real runners; the weekly
``profile-loop`` schedule (``loop_job.py``) wires the same engine.

Adoption is ALWAYS human-gated: when a model's deterministic next action
is ``adopt`` the engine records a ``ready_to_adopt`` outcome and stops —
it never calls the adopt route (there is no adopt runner).

Budget is a hard gate at three nested windows — daily / weekly / monthly
(the tightest one binds) — plus a daily run-count cap, all read from
``job_runs.jsonl``. A budget/cap of 0 disables that gate.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Optional

from model_harness.workflow import job_runs

logger = logging.getLogger(__name__)

# Per-model advance cap: bounds the loop if a step ever fails to move the
# deterministic state machine forward (defence in depth, not the normal path).
_MAX_STEPS_PER_MODEL = 8


def gate_reasons(policy: dict, runs: list, now=None) -> Optional[tuple]:
    """Why the loop must stop now, or None if within all limits.

    Returns ``(tag, human_reason)`` where tag is ``budget`` or ``run_cap``.
    The tightest set budget window binds; a 0 budget/cap disables that
    gate. Spend/run counts come from ``job_runs.subtotals`` (rolling
    windows ending ``now``)."""
    subs = job_runs.subtotals(runs, now)
    daily_cap = float(policy.get("daily_budget_usd") or 0)
    weekly_cap = float(policy.get("weekly_budget_usd") or 0)
    monthly_cap = float(policy.get("monthly_budget_usd") or 0)
    max_runs = int(policy.get("max_runs_per_day") or 0)
    if daily_cap > 0 and subs["day"]["cost_usd"] >= daily_cap:
        return ("budget",
                f"daily budget spent (${subs['day']['cost_usd']:.2f}"
                f"/${daily_cap:.2f})")
    if weekly_cap > 0 and subs["week"]["cost_usd"] >= weekly_cap:
        return ("budget",
                f"weekly budget spent (${subs['week']['cost_usd']:.2f}"
                f"/${weekly_cap:.2f})")
    if monthly_cap > 0 and subs["month"]["cost_usd"] >= monthly_cap:
        return ("budget",
                f"monthly budget spent (${subs['month']['cost_usd']:.2f}"
                f"/${monthly_cap:.2f})")
    if max_runs > 0 and subs["day"]["runs"] >= max_runs:
        return ("run_cap",
                f"daily run cap reached ({subs['day']['runs']}/{max_runs})")
    return None


def run_autopilot_once(
    *,
    policy: dict,
    status_fn: Callable[[str], dict],
    run_baseline_fn: Optional[Callable] = None,
    run_profile_optimize_fn: Optional[Callable] = None,
    evaluate_fn: Optional[Callable] = None,
    load_runs_fn: Optional[Callable[[], list]] = None,
    evidence_fn: Optional[Callable[[str], int]] = None,
    now=None,
    stagger: bool = False,
) -> list[dict]:
    """Run one autopilot cycle over the policy's enabled models (priority
    order). Returns a list of per-model result entries::

        {model, stage_before, stage_after, actions: [...],
         cost_usd, outcome, next}

    ``outcome`` ∈ {ready_to_adopt, wait, skipped:budget, skipped:run_cap,
    skipped:evidence, skipped:stagger, done, error}. Adoption is never
    performed here — there is no adopt runner to call. ``manual`` autonomy
    is enforced by the caller (it simply does not invoke this function).

    Phase 3:
      - ``stagger=True`` (scheduled cycles) considers a model only when
        its ``interval_weeks`` week slot matches the current ISO week;
        manual runs (the default) process every enabled model.
      - ``evidence_fn(model) -> int`` counts new low-scored traces for the
        model; with ``min_new_traces > 0`` the optimizer step is skipped
        (``skipped:evidence``) until enough new evidence landed."""
    now = now or datetime.now()
    models_cfg = policy.get("models") or {}
    enabled = sorted(
        (m for m, c in models_cfg.items()
         if isinstance(c, dict) and c.get("enabled")),
        key=lambda m: (int(models_cfg[m].get("priority") or 99), m),
    )
    optimizer_model = policy.get("optimizer_model") or "default"
    reps = int(policy.get("eval_repetitions") or 1)

    # Phase 3 staggering: partition enabled models into due / not-due for
    # this cycle. interval_weeks <= 1 is always due.
    due, staggered_out = enabled, []
    if stagger:
        week = now.isocalendar()[1]
        due, staggered_out = [], []
        for m in enabled:
            interval = max(1, int(models_cfg[m].get("interval_weeks") or 1))
            if interval <= 1 or (week - int(
                    models_cfg[m].get("priority") or 99)) % interval == 0:
                due.append(m)
            else:
                staggered_out.append((m, interval))

    results = [
        _advance_model(
            model, policy, status_fn, run_baseline_fn,
            run_profile_optimize_fn, evaluate_fn, load_runs_fn,
            evidence_fn, optimizer_model, reps, now,
        )
        for model in due
    ]
    results.extend(
        {"model": m, "stage_before": None, "stage_after": None,
         "actions": [{"action": "skipped",
                      "reason": f"staggered: every {interval} weeks "
                                "(not this cycle)"}],
         "cost_usd": 0.0, "outcome": "skipped:stagger", "next": None}
        for m, interval in staggered_out
    )
    return results


def _advance_model(model, policy, status_fn, run_baseline_fn,
                   run_profile_optimize_fn, evaluate_fn, load_runs_fn,
                   evidence_fn, optimizer_model, reps, now) -> dict:
    actions = []
    cost = 0.0
    card = status_fn(model)
    stage_before = card.get("stage")

    for _ in range(_MAX_STEPS_PER_MODEL):
        kind = (card.get("next_action") or {}).get("kind")
        if kind in ("wait", "adopt"):
            break

        # Aggregate budget gate — re-checked each step (spend accumulates).
        runs = load_runs_fn() if load_runs_fn else []
        gate = gate_reasons(policy, runs, now)
        if gate is not None:
            tag, reason = gate
            actions.append({"action": "skipped", "reason": reason})
            return _result(model, stage_before, card, actions, cost,
                           f"skipped:{tag}")

        run_cap = float(
            (policy.get("models") or {}).get(model, {}).get("run_cap_usd")
            or 0)
        if kind == "run_baseline":
            res = _call(run_baseline_fn, model, run_cap)
        elif kind == "run_optimize":
            # Phase 3 evidence gate: only write a NEW proposal when enough
            # new low-scored traces landed since the last one. Fail-open
            # when the counter errors — the budget gates still protect.
            min_new = int(policy.get("min_new_traces") or 0)
            if min_new > 0 and evidence_fn is not None:
                try:
                    count = int(evidence_fn(model) or 0)
                except Exception:
                    count = min_new  # broken counter -> gate passes
                if count < min_new:
                    actions.append({
                        "action": "skipped",
                        "reason": (f"insufficient trace evidence "
                                   f"({count} new low-scored < {min_new})"),
                    })
                    return _result(model, stage_before, card, actions, cost,
                                   "skipped:evidence")
            res = _call(run_profile_optimize_fn, model, optimizer_model)
        elif kind == "evaluate":
            patch = (card.get("pending_patch") or {}).get("name")
            res = _call(evaluate_fn, patch, model, reps, run_cap)
        else:
            break  # unknown action — stop safely

        actions.append(_summarize_action(kind, res))
        cost += float((res or {}).get("cost_usd") or 0)
        if not (res or {}).get("ok"):
            return _result(model, stage_before, card, actions, cost, "error")

        card = status_fn(model)  # recompute for the next step

    kind = (card.get("next_action") or {}).get("kind")
    if kind == "adopt":
        outcome = "ready_to_adopt"
    elif kind == "wait":
        outcome = "wait"
    else:
        outcome = "done"
    return _result(model, stage_before, card, actions, cost, outcome)


def _call(fn, *args):
    """Invoke a runner, never letting one failure kill the whole cycle."""
    if fn is None:
        return {"ok": False, "error": "no runner wired for this step"}
    try:
        res = fn(*args)
        if not isinstance(res, dict):
            return {"ok": False, "error": "runner returned a non-dict"}
        return res
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("autopilot runner failed (args=%r)", args, exc_info=True)
        return {"ok": False, "error": str(exc)[:200]}


def _summarize_action(kind, res) -> dict:
    res = res or {}
    return {
        "action": kind,
        "ok": bool(res.get("ok")),
        "skipped": res.get("skipped"),
        "error": res.get("error"),
        "cost_usd": res.get("cost_usd"),
        "detail": res.get("detail"),
    }


def _result(model, stage_before, card, actions, cost, outcome) -> dict:
    return {
        "model": model,
        "stage_before": stage_before,
        "stage_after": card.get("stage"),
        "actions": actions,
        "cost_usd": round(cost, 6),
        "outcome": outcome,
        "next": (card.get("next_action") or {}).get("kind"),
    }
