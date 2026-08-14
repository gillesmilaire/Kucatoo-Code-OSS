"""
Loop policy module + GET/PATCH /api/loop/policy routes.

Offline: the policy module is exercised directly against tmp_path; the
routes are exercised through a real Flask client with a fake harness +
scheduler (same shape as test_profile_loop_status.py).
"""

from __future__ import annotations

import json
import types
from datetime import datetime

import pytest
from flask import Flask

from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes
from model_harness.workflow import loop_policy
from model_harness.workflow.scheduler import WorkflowSchedulerEngine


# ── module: defaults, normalize, round-trip, corrupt fallback ──────────

def test_default_policy_seeds_models_in_priority_order():
    p = loop_policy.default_policy(["a", "b", "c"])
    assert p["autonomy"] == "review_adopt"
    assert p["min_new_traces"] == 0  # evidence gate off by default
    assert p["models"] == {
        "a": {"enabled": True, "priority": 1, "run_cap_usd": 5.0,
              "interval_weeks": 1},
        "b": {"enabled": True, "priority": 2, "run_cap_usd": 5.0,
              "interval_weeks": 1},
        "c": {"enabled": True, "priority": 3, "run_cap_usd": 5.0,
              "interval_weeks": 1},
    }


def test_normalize_clamps_and_drops_unknown_keys():
    p = loop_policy.normalize(
        {
            "autonomy": "bogus",
            "daily_budget_usd": -5,
            "max_runs_per_day": "3",
            "eval_repetitions": 0,
            "unknown_key": "dropped",
        },
        models=["m"],
    )
    assert p["autonomy"] == "review_adopt"  # unknown level -> default
    assert p["daily_budget_usd"] == 0.0  # negative clamped to 0
    assert p["max_runs_per_day"] == 3
    assert p["eval_repetitions"] == 1  # min 1
    assert "unknown_key" not in p
    assert p["models"]["m"]["enabled"] is True


def test_normalize_preserves_edits_and_seeds_new_models():
    p = loop_policy.normalize(
        {"models": {"a": {"enabled": False, "priority": 2,
                          "run_cap_usd": 1.5}}},
        models=["a", "b"],
    )
    # 'a' edits preserved (interval_weeks default filled), 'b' seeded
    assert p["models"]["a"] == {"enabled": False, "priority": 2,
                                "run_cap_usd": 1.5, "interval_weeks": 1}
    assert p["models"]["b"]["enabled"] is True
    assert p["models"]["b"]["priority"] >= 1


def test_normalize_validates_phase3_fields():
    p = loop_policy.normalize(
        {"min_new_traces": "-3",
         "models": {"a": {"interval_weeks": 0},
                    "b": {"interval_weeks": "4"}}},
        models=["a", "b"],
    )
    assert p["min_new_traces"] == 0  # negative clamped to "off"
    assert p["models"]["a"]["interval_weeks"] == 1  # <1 clamped to 1
    assert p["models"]["b"]["interval_weeks"] == 4  # numeric strings ok


def test_save_load_round_trip(tmp_path):
    loop_policy.save_policy(
        str(tmp_path),
        {"autonomy": "manual", "daily_budget_usd": 9,
         "models": {"x": {"enabled": False, "priority": 1,
                          "run_cap_usd": 2}}},
        models=["x", "y"],
    )
    loaded = loop_policy.load_policy(str(tmp_path), models=["x", "y"])
    assert loaded["autonomy"] == "manual"
    assert loaded["daily_budget_usd"] == 9.0
    assert loaded["models"]["x"]["enabled"] is False
    assert loaded["models"]["y"]["enabled"] is True  # seeded on load
    # the file on disk is exactly the normalized JSON
    raw = json.loads((tmp_path / "loop_policy.json").read_text("utf-8"))
    assert raw == loaded


def test_load_missing_file_returns_defaults(tmp_path):
    p = loop_policy.load_policy(str(tmp_path), models=["m"])
    assert p["autonomy"] == "review_adopt"
    assert p["models"]["m"]["enabled"] is True


def test_load_corrupt_file_returns_defaults(tmp_path):
    (tmp_path / "loop_policy.json").write_text("{ not json", "utf-8")
    p = loop_policy.load_policy(str(tmp_path), models=["m"])
    assert p["autonomy"] == "review_adopt"
    assert p["models"]["m"]["enabled"] is True


# ── routes: GET/PATCH round-trip + spend readouts ──────────────────────

class _FakeExecutor:
    async def execute(self, workflow, initial_vars=None, triggered_by="manual"):
        return types.SimpleNamespace(
            status=types.SimpleNamespace(value="completed"),
            execution_id="exec-fake",
        )


class _FakeHarness:
    def __init__(self, scheduler):
        self.workflow_scheduler = scheduler
        self.registry = {"alpha": object(), "beta": object()}


@pytest.fixture
def env(monkeypatch, tmp_path):
    scheduler = WorkflowSchedulerEngine(
        executor=_FakeExecutor(), storage_path=str(tmp_path / "schedules")
    )
    harness = _FakeHarness(scheduler)
    monkeypatch.setattr(routes_scheduler, "get_harness", lambda: harness)
    monkeypatch.setattr(routes_scheduler, "_PROPOSALS_DIR",
                        tmp_path / "proposals")
    monkeypatch.setattr(routes_scheduler, "_FLASH_OPT_SUITE",
                        tmp_path / "suite.json")
    app = Flask("test_loop_policy")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {"data_dir": tmp_path}
    register_routes(app)
    return {"client": app.test_client(), "root": tmp_path,
            "proposals": tmp_path / "proposals"}


def test_policy_get_returns_defaults_and_zero_spent(env):
    res = env["client"].get("/api/loop/policy")
    assert res.status_code == 200
    body = res.get_json()
    assert body["ok"]
    pol = body["policy"]
    assert pol["autonomy"] == "review_adopt"
    assert set(pol["models"]) == {"alpha", "beta"}
    assert body["spent"] == {"daily": 0.0, "weekly": 0.0, "monthly": 0.0}


def test_policy_patch_round_trips_and_persists(env):
    res = env["client"].patch("/api/loop/policy", json={
        "autonomy": "manual",
        "models": {"alpha": {"enabled": False}},
    })
    assert res.status_code == 200
    pol = res.get_json()["policy"]
    assert pol["autonomy"] == "manual"
    assert pol["models"]["alpha"]["enabled"] is False
    assert pol["models"]["beta"]["enabled"] is True  # untouched
    # a fresh GET (no restart) sees the persisted change — the freshness fix
    got = env["client"].get("/api/loop/policy").get_json()["policy"]
    assert got["autonomy"] == "manual"
    assert got["models"]["alpha"]["enabled"] is False


def test_policy_patch_rejects_full_autonomy(env):
    # 'full' auto-adopt is intentionally not offered -> clamped back
    res = env["client"].patch("/api/loop/policy", json={"autonomy": "full"})
    assert res.status_code == 200
    assert res.get_json()["policy"]["autonomy"] == "review_adopt"


def test_policy_spent_reflects_job_runs(env):
    # Two cost records dated "now" land in the daily/weekly/monthly windows.
    now = datetime.now().isoformat(timespec="seconds")
    log = env["root"] / "job_runs.jsonl"
    log.write_text(
        "\n".join(
            json.dumps({
                "ts": now, "execution_id": f"e{i}", "workflow_id":
                "profile-optimize", "schedule_id": "s",
                "triggered_by": "manual", "status": "completed",
                "duration_s": 10, "model_id": "alpha",
                "tokens": {"prompt": 0, "completion": 0, "total": 1000},
                "cost_usd": c,
            })
            for i, c in enumerate((1.5, 2.5))
        ) + "\n",
        "utf-8",
    )
    spent = env["client"].get("/api/loop/policy").get_json()["spent"]
    assert spent["daily"] == 4.0  # 1.5 + 2.5, both within 24h
    assert spent["weekly"] == 4.0
    assert spent["monthly"] == 4.0


# ── job registration + "Run autopilot now" routes ──────────────────────

def test_profile_loop_job_registers_disabled(tmp_path):
    from model_harness.workflow.loop_job import (
        DEFAULT_SCHEDULE_ID,
        WORKFLOW_ID,
        register_profile_loop_job,
    )

    sched = WorkflowSchedulerEngine(
        executor=_FakeExecutor(), storage_path=str(tmp_path / "schedules"))
    register_profile_loop_job(sched)
    assert WORKFLOW_ID in sched._workflows
    assert DEFAULT_SCHEDULE_ID in sched._schedules
    assert sched._schedules[DEFAULT_SCHEDULE_ID].enabled is False
    # idempotent
    register_profile_loop_job(sched)
    assert len([s for s in sched._schedules if s == DEFAULT_SCHEDULE_ID]) == 1


def test_loop_runs_empty(env):
    routes_scheduler._LOOP_RUNS.clear()
    body = env["client"].get("/api/loop/runs").get_json()
    assert body["ok"]
    assert body["runs"] == []


def test_loop_run_starts_cycle_and_records_results(env, monkeypatch):
    import time
    import model_harness.workflow.loop_runner as lr

    routes_scheduler._LOOP_RUNS.clear()
    # Replace the real runners (which spawn subprocesses) with a fake.
    monkeypatch.setattr(lr, "run_autopilot_real", lambda **kw: [{
        "model": "alpha", "outcome": "wait", "cost_usd": 0.0,
        "actions": [], "next": "wait",
        "stage_before": "optimized", "stage_after": "optimized",
    }])

    res = env["client"].post("/api/loop/run")
    assert res.status_code == 202
    assert res.get_json()["ok"]
    run_id = res.get_json()["run_id"]

    entry = None
    for _ in range(50):  # wait for the background thread (~<=5s)
        entry = next(
            (r for r in env["client"].get("/api/loop/runs").get_json()["runs"]
             if r["run_id"] == run_id), None)
        if entry and entry["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert entry is not None
    assert entry["status"] == "done"
    assert entry["results"][0]["model"] == "alpha"


def test_loop_run_refuses_duplicate(env):
    routes_scheduler._LOOP_RUNS.clear()
    routes_scheduler._LOOP_RUNS.insert(0, {
        "run_id": "x", "status": "running", "started_at": "t",
        "ended_at": None, "results": [], "error": None})
    try:
        res = env["client"].post("/api/loop/run")
        assert res.status_code == 409
    finally:
        routes_scheduler._LOOP_RUNS.clear()


def test_manual_schedule_run_refuses_profile_loop(env):
    # The profile-loop schedule is driven by the engine, not a bare run.
    routes_scheduler._LOOP_RUNS.clear()
    from model_harness.workflow.loop_job import register_profile_loop_job
    sched = routes_scheduler._scheduler()
    register_profile_loop_job(sched)
    res = env["client"].post("/api/schedules/profile-loop-weekly/run")
    assert res.status_code == 409
    assert "Run autopilot now" in res.get_json()["error"]


# ── Phase 3: policy fields + loop history + summary/evidence units ─────

def test_policy_patch_accepts_phase3_fields(env):
    res = env["client"].patch("/api/loop/policy", json={
        "min_new_traces": 2,
        "models": {"alpha": {"interval_weeks": 4}},
    })
    assert res.status_code == 200
    pol = res.get_json()["policy"]
    assert pol["min_new_traces"] == 2
    assert pol["models"]["alpha"]["interval_weeks"] == 4
    got = env["client"].get("/api/loop/policy").get_json()["policy"]
    assert got["min_new_traces"] == 2
    assert got["models"]["alpha"]["interval_weeks"] == 4


def test_loop_history_lists_cycles_newest_first(env):
    env["proposals"].mkdir(exist_ok=True)
    for stamp, cost, model in (
        ("20260813_100000", 1.0, "alpha"),
        ("20260814_100000", 2.5, "beta"),
    ):
        (env["proposals"] / f"{stamp}-autopilot.json").write_text(
            json.dumps({
                "stamp": stamp,
                "started": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
                           f"T10:00:00",
                "cost_usd": cost,
                "results": [{"model": model, "outcome": "wait",
                             "cost_usd": cost, "actions": [],
                             "next": "wait"}],
            }),
            encoding="utf-8",
        )
    # a corrupt summary is tolerated, not fatal
    (env["proposals"] / "20260812_100000-autopilot.json").write_text(
        "{ nope", encoding="utf-8")
    body = env["client"].get("/api/loop/history").get_json()
    assert body["ok"]
    cycles = body["cycles"]
    assert [c["stamp"] for c in cycles] == ["20260814_100000",
                                            "20260813_100000"]
    assert cycles[0]["cost_usd"] == 2.5
    assert cycles[0]["models"] == ["beta"]


def test_loop_history_empty_when_no_artifacts(env):
    body = env["client"].get("/api/loop/history").get_json()
    assert body["ok"]
    assert body["cycles"] == []


def test_write_summary_writes_md_and_json(tmp_path):
    from model_harness.workflow import loop_runner

    now = datetime(2026, 8, 14, 12, 0, 0)
    results = [{"model": "m1", "outcome": "ready_to_adopt",
                "stage_before": "proposed", "stage_after": "proposed",
                "actions": [{"action": "evaluate", "ok": True,
                             "skipped": None, "error": None,
                             "cost_usd": 0.7, "detail": "passed"}],
                "cost_usd": 0.7, "next": "adopt"}]
    loop_runner._write_summary(tmp_path, results, now)
    data = json.loads(
        (tmp_path / "20260814_120000-autopilot.json").read_text("utf-8"))
    assert data["stamp"] == "20260814_120000"
    assert data["cost_usd"] == 0.7
    assert data["results"] == results
    md = (tmp_path / "20260814_120000-autopilot.md").read_text("utf-8")
    assert "m1" in md and "ready_to_adopt" in md


def test_count_new_low_traces_since_last_proposal(tmp_path):
    from model_harness.workflow import loop_runner

    proposals = tmp_path / "proposals"
    proposals.mkdir()
    # alpha's last proposal landed 2026-08-13 00:00
    (proposals / "20260813_000000-alpha.md").write_text("x", "utf-8")
    log = tmp_path / "analysis_log.jsonl"
    rows = [
        # before the proposal, low -> excluded
        {"ts": "2026-08-12T10:00:00", "model": "alpha",
         "scores": {"quality": 3.0, "efficiency": 5.0, "process": 4.0}},
        # after the proposal, low -> counted
        {"ts": "2026-08-13T12:00:00", "model": "alpha",
         "scores": {"quality": 7.0, "efficiency": 4.0, "process": 8.0}},
        # after the proposal, but not low -> not counted
        {"ts": "2026-08-14T09:00:00", "model": "alpha",
         "scores": {"quality": 8.0, "efficiency": 7.0, "process": 9.0}},
        # other model -> not counted
        {"ts": "2026-08-14T10:00:00", "model": "beta",
         "scores": {"quality": 2.0, "efficiency": 2.0, "process": 2.0}},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")

    assert loop_runner._count_new_low_traces(
        str(tmp_path), proposals, "alpha") == 1
    # no proposal on record for beta -> all low records in the log count
    assert loop_runner._count_new_low_traces(
        str(tmp_path), proposals, "beta") == 1
    # unknown model -> 0
    assert loop_runner._count_new_low_traces(
        str(tmp_path), proposals, "gamma") == 0


def test_proposal_estimate_scales_passes_and_adds_margin(env, monkeypatch):
    # A valid suite (load_suite_split validates; empty task lists fail).
    # The heldout task carries heavier caps so the two splits estimate
    # differently — the bug this pins: heldout_budget must come from the
    # HELDOUT split (what run_heldout_check gates on), not the visible one.
    suite = env["root"] / "suite_valid.json"
    suite.write_text(json.dumps({
        "name": "flash-opt-suite", "version": "1.2",
        "tasks": [
            {"id": "t1", "query": "do the thing", "split": "visible",
             "max_tokens": 5000, "max_steps": 8,
             "required_substrings": ["thing"]},
            {"id": "t2", "query": "hold out the thing", "split": "heldout",
             "max_tokens": 9000, "max_steps": 9,
             "required_substrings": ["thing2"]},
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(routes_scheduler, "_FLASH_OPT_SUITE", suite)
    monkeypatch.setenv("DATA_DIR", str(env["root"]))  # estimator store

    res = env["client"].get(
        "/api/profile-proposals/20260801_120000-alpha.patch.json/estimate"
        "?reps=3")
    assert res.status_code == 200
    body = res.get_json()
    assert body["ok"]
    assert body["model"] == "alpha"
    one = body["one_pass"]
    assert one["cost_usd"] > 0 and one["tokens"] > 0
    # evaluate = 2 arms x 3 reps = 6 passes
    assert body["evaluate"]["passes"] == 6
    assert body["evaluate"]["cost_usd"] == round(one["cost_usd"] * 6, 2)
    assert body["evaluate"]["tokens"] == round(one["tokens"] * 6)
    # heldout = 1 pass on the HELDOUT split, estimated independently the
    # same way run_heldout_check does
    from model_harness.evals import budget as budget_mod
    from model_harness.evals.proposal_eval import (
        HELDOUT_SPLIT,
        _seed_from_suite,
        load_suite_split,
    )

    hs = load_suite_split(suite, HELDOUT_SPLIT)
    heldout_one = budget_mod.estimate_run(
        "alpha", f"suite:{hs.name}", len(hs.tasks),
        **_seed_from_suite(hs))
    # First adoption for a model: the gate runs BOTH arms (pre-patch
    # baseline + candidate) -> 2 passes until a baseline is on record.
    assert body["heldout"]["passes"] == 2
    assert body["first_adoption"] is True
    assert body["heldout"]["cost_usd"] == round(
        heldout_one["cost_usd"] * 2, 2)
    assert body["heldout"]["cost_usd"] != round(one["cost_usd"], 2)
    assert body["heldout_budget"] >= heldout_one["cost_usd"] * 2 * 1.10
    # With a held-out baseline on record, the gate costs a single pass.
    adoptions = env["root"] / "profile_adoptions"
    adoptions.mkdir(parents=True, exist_ok=True)
    (adoptions / "heldout-baseline-alpha.json").write_text(
        '{"pass_rate": 0.5}', encoding="utf-8")
    body2 = env["client"].get(
        "/api/profile-proposals/20260801_120000-alpha.patch.json/estimate"
        "?reps=3").get_json()
    assert body2["heldout"]["passes"] == 1
    assert body2["first_adoption"] is False
    assert body2["heldout"]["cost_usd"] == round(heldout_one["cost_usd"], 2)
    # budgets = estimate x 1.10 rounded UP to the cent -> never under
    assert body["evaluate_budget"] >= one["cost_usd"] * 6 * 1.10
    # confidence ladder: 1..3 reps, each 2 passes per rep
    ladder = body["reps_options"]
    assert [o["reps"] for o in ladder] == [1, 2, 3]
    for o in ladder:
        assert o["passes"] == 2 * o["reps"]
        assert o["cost_usd"] == round(one["cost_usd"] * 2 * o["reps"], 2)
        assert o["budget_usd"] >= o["cost_usd"] * 1.10
    # headroom from the (empty) cost log + default policy caps
    hr = body["headroom"]
    assert hr["weekly"] == {"cap": 60.0, "spent": 0.0, "remaining": 60.0}
    assert hr["daily"]["cap"] == 20.0
    assert hr["monthly"]["remaining"] == 100.0


def test_proposal_estimate_rejects_non_patch(env):
    res = env["client"].get(
        "/api/profile-proposals/20260801_120000-alpha.md/estimate")
    assert res.status_code == 400

