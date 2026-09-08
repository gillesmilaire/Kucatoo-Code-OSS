"""
Autopilot engine (model_harness.workflow.loop_engine) — pure orchestration.

All side effects are behind fakes: a status_fn that plays the deterministic
state machine, and runner callables that advance per-model state. No real
LLM, eval subprocess, or schedule run is touched. Adoption is structurally
impossible (there is no adopt runner) — the tests assert it.
"""

from __future__ import annotations

from datetime import datetime

from model_harness.workflow import loop_engine


def _policy(**over):
    p = {
        "daily_budget_usd": 0,
        "weekly_budget_usd": 0,
        "monthly_budget_usd": 0,
        "max_runs_per_day": 0,
        "optimizer_model": "glm-5.2",
        "eval_repetitions": 2,
        "models": {"m1": {"enabled": True, "priority": 1, "run_cap_usd": 5.0}},
    }
    p.update(over)
    return p


class _FakeLoop:
    """Plays the state machine + records runner calls. Each runner advances
    the model's state and spends into ``runs`` (returned by load_runs_fn)
    so the engine's per-step budget re-check has something to see."""

    def __init__(self, now):
        self.now = now
        self.state = {}        # model -> stage
        self.verdict = {}      # model -> pending patch verdict
        self.calls = []
        self.runs = []
        self.baseline_cost = 0.5
        self.optimize_cost = 1.0
        self.eval_cost = 0.7

    def set_model(self, model, stage, verdict=None):
        self.state[model] = stage
        if verdict is not None:
            self.verdict[model] = verdict

    def status_fn(self, model):
        stage = self.state.get(model, "unprofiled")
        pending, kind = None, "wait"
        if stage == "unprofiled":
            kind = "run_baseline"
        elif stage == "baseline":
            kind = "run_optimize"
        elif stage == "proposed":
            v = self.verdict.get(model, "pending")
            pending = {"name": f"patch-{model}.json", "verdict": v}
            kind = {"pending": "evaluate", "adopt": "adopt"}.get(v, "wait")
        return {"model": model, "stage": stage, "pending_patch": pending,
                "next_action": {"kind": kind, "label": kind, "reason": ""}}

    def _spend(self, c):
        self.runs.append({"ts": self.now.isoformat(timespec="seconds"),
                          "cost_usd": c, "tokens": {"total": 1}})

    def load_runs_fn(self):
        return list(self.runs)

    def run_baseline_fn(self, model, run_cap):
        self.calls.append(("baseline", model, run_cap))
        self.state[model] = "baseline"
        self._spend(self.baseline_cost)
        return {"ok": True, "cost_usd": self.baseline_cost,
                "detail": "baseline ran"}

    def run_profile_optimize_fn(self, model, optimizer):
        self.calls.append(("optimize", model, optimizer))
        self.state[model] = "proposed"
        self.verdict[model] = "pending"
        self._spend(self.optimize_cost)
        return {"ok": True, "cost_usd": self.optimize_cost,
                "detail": "proposal written"}

    def evaluate_fn(self, patch, model, reps, run_cap):
        self.calls.append(("evaluate", model, reps, run_cap))
        self.verdict[model] = "adopt"  # gates pass -> adopt-ready
        self._spend(self.eval_cost)
        return {"ok": True, "cost_usd": self.eval_cost, "detail": "passed"}


def _run(loop, policy, now, **kw):
    return loop_engine.run_autopilot_once(
        policy=policy, status_fn=loop.status_fn,
        run_baseline_fn=loop.run_baseline_fn,
        run_profile_optimize_fn=loop.run_profile_optimize_fn,
        evaluate_fn=loop.evaluate_fn,
        load_runs_fn=loop.load_runs_fn, now=now, **kw)


def test_unprofiled_advances_to_ready_to_adopt():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    results = _run(loop, _policy(), now)
    assert len(results) == 1
    r = results[0]
    assert r["model"] == "m1"
    assert r["outcome"] == "ready_to_adopt"
    assert [c[0] for c in loop.calls] == ["baseline", "optimize", "evaluate"]
    assert "adopt" not in [c[0] for c in loop.calls]  # never adopted
    assert r["cost_usd"] == round(0.5 + 1.0 + 0.7, 6)
    assert r["stage_after"] == "proposed"
    assert r["next"] == "adopt"


def test_optimized_model_waits_with_no_actions():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "optimized")
    r = _run(loop, _policy(), now)[0]
    assert r["outcome"] == "wait"
    assert r["actions"] == []
    assert loop.calls == []


def test_daily_budget_stops_before_any_action():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    loop.runs.append({"ts": now.isoformat(timespec="seconds"),
                      "cost_usd": 25.0, "tokens": {"total": 1}})
    r = _run(loop, _policy(daily_budget_usd=20), now)[0]
    assert r["outcome"] == "skipped:budget"
    assert loop.calls == []  # nothing launched
    assert r["actions"][0]["action"] == "skipped"


def test_weekly_budget_stops():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    loop.runs.append({"ts": now.isoformat(timespec="seconds"),
                      "cost_usd": 25.0, "tokens": {"total": 1}})
    r = _run(loop, _policy(daily_budget_usd=1000, weekly_budget_usd=20), now)[0]
    assert r["outcome"] == "skipped:budget"


def test_monthly_budget_stops():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    loop.runs.append({"ts": now.isoformat(timespec="seconds"),
                      "cost_usd": 25.0, "tokens": {"total": 1}})
    r = _run(loop, _policy(daily_budget_usd=1000, weekly_budget_usd=1000,
                           monthly_budget_usd=20), now)[0]
    assert r["outcome"] == "skipped:budget"


def test_run_cap_stops():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    # two runs already today -> max_runs_per_day=2 trips before acting
    for _ in range(2):
        loop.runs.append({"ts": now.isoformat(timespec="seconds"),
                          "cost_usd": 0.1, "tokens": {"total": 1}})
    r = _run(loop, _policy(max_runs_per_day=2), now)[0]
    assert r["outcome"] == "skipped:run_cap"
    assert loop.calls == []


def test_zero_budget_disables_gate():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    loop.runs.append({"ts": now.isoformat(timespec="seconds"),
                      "cost_usd": 9999.0, "tokens": {"total": 1}})
    # all caps 0 -> gates disabled -> the model still advances fully
    r = _run(loop, _policy(), now)[0]
    assert r["outcome"] == "ready_to_adopt"


def test_gate_is_rechecked_each_step():
    # Tight daily budget: the baseline spends enough that the next step
    # (optimize) trips the gate mid-cycle.
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    r = _run(loop, _policy(daily_budget_usd=loop.baseline_cost), now)[0]
    assert r["outcome"] == "skipped:budget"
    # exactly one action ran (the baseline), then the gate tripped
    assert [c[0] for c in loop.calls] == ["baseline"]


def test_runner_failure_records_error():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")

    def boom(model, run_cap):
        return {"ok": False, "error": "kaboom"}

    r = loop_engine.run_autopilot_once(
        policy=_policy(), status_fn=loop.status_fn, run_baseline_fn=boom,
        run_profile_optimize_fn=loop.run_profile_optimize_fn,
        evaluate_fn=loop.evaluate_fn, load_runs_fn=loop.load_runs_fn,
        now=now)[0]
    assert r["outcome"] == "error"
    assert r["actions"] == [{"action": "run_baseline", "ok": False,
                             "skipped": None, "error": "kaboom",
                             "cost_usd": None, "detail": None}]


def test_disabled_models_are_not_processed():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    loop.set_model("m2", "unprofiled")
    policy = _policy(models={"m1": {"enabled": True, "priority": 1,
                                    "run_cap_usd": 5},
                             "m2": {"enabled": False, "priority": 2,
                                    "run_cap_usd": 5}})
    results = _run(loop, policy, now)
    assert [r["model"] for r in results] == ["m1"]
    assert all("m2" not in c for c in loop.calls)


def test_models_processed_in_priority_order():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("alpha", "unprofiled")
    loop.set_model("beta", "unprofiled")
    policy = _policy(models={
        "alpha": {"enabled": True, "priority": 5, "run_cap_usd": 5},
        "beta": {"enabled": True, "priority": 1, "run_cap_usd": 5},
    })
    results = _run(loop, policy, now)
    assert [r["model"] for r in results] == ["beta", "alpha"]


# ── Phase 3: weekly staggering + trace-evidence gate ───────────────────

def test_stagger_considers_only_due_week_slots():
    now = datetime.now()
    loop = _FakeLoop(now)
    for m in ("m1", "m2", "m3"):
        loop.set_model(m, "unprofiled")
    policy = _policy(models={
        # m1/m2 alternate weeks (interval 2); m3 runs every cycle
        "m1": {"enabled": True, "priority": 1, "run_cap_usd": 5,
               "interval_weeks": 2},
        "m2": {"enabled": True, "priority": 2, "run_cap_usd": 5,
               "interval_weeks": 2},
        "m3": {"enabled": True, "priority": 3, "run_cap_usd": 5,
               "interval_weeks": 1},
    })
    results = _run(loop, policy, now, stagger=True)
    by_model = {r["model"]: r for r in results}
    # exactly one of the interval-2 models is due in any given week
    outcomes = (by_model["m1"]["outcome"], by_model["m2"]["outcome"])
    assert sorted(outcomes) == ["ready_to_adopt", "skipped:stagger"]
    # interval 1 is always due
    assert by_model["m3"]["outcome"] == "ready_to_adopt"
    # the staggered-out model did nothing
    out_model = ("m1" if outcomes[0] == "skipped:stagger" else "m2")
    assert by_model[out_model]["actions"][0]["action"] == "skipped"
    assert out_model not in [c[1] for c in loop.calls]


def test_stagger_off_for_manual_runs():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    policy = _policy(models={
        "m1": {"enabled": True, "priority": 1, "run_cap_usd": 5,
               "interval_weeks": 4},
    })
    # default (manual) run: every enabled model is due regardless of slot
    results = _run(loop, policy, now)
    assert results[0]["outcome"] == "ready_to_adopt"


def test_evidence_gate_blocks_optimize_until_enough_traces():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    policy = _policy(min_new_traces=2)
    results = _run(loop, policy, now, evidence_fn=lambda m: 1)
    r = results[0]
    # baseline is NOT evidence-gated; the optimizer step is
    assert [c[0] for c in loop.calls] == ["baseline"]
    assert r["outcome"] == "skipped:evidence"
    assert r["actions"][-1]["action"] == "skipped"
    assert "1 new low-scored < 2" in r["actions"][-1]["reason"]


def test_evidence_gate_passes_at_threshold():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    results = _run(loop, _policy(min_new_traces=2), now,
                   evidence_fn=lambda m: 2)
    assert results[0]["outcome"] == "ready_to_adopt"
    assert [c[0] for c in loop.calls] == ["baseline", "optimize",
                                          "evaluate"]


def test_evidence_gate_fails_open_on_counter_error():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")

    def broken(model):
        raise RuntimeError("log unreadable")

    results = _run(loop, _policy(min_new_traces=5), now,
                   evidence_fn=broken)
    assert results[0]["outcome"] == "ready_to_adopt"  # gate passed


def test_evidence_gate_disabled_when_min_is_zero():
    now = datetime.now()
    loop = _FakeLoop(now)
    loop.set_model("m1", "unprofiled")
    results = _run(loop, _policy(), now, evidence_fn=lambda m: 0)
    assert results[0]["outcome"] == "ready_to_adopt"
