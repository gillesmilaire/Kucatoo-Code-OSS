"""
Model-loop status API — GET /api/profile-loop/status — and execution
record deletion — DELETE /api/job-runs/<execution_id>.

Offline: a real WorkflowSchedulerEngine with a fake executor, a fake
harness exposing a model registry, and all loop evidence (profiles,
proposals, eval reports, adoptions) written into tmp_path. The
proposals dir, suite file and profiles dir are pointed at tmp_path so
the real repo is never touched.
"""

from __future__ import annotations

import json
import types

import pytest
from flask import Flask

from model_harness.core import profiles
from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes
from model_harness.workflow.scheduler import WorkflowSchedulerEngine

MODEL = "deepseek-v4-flash"
OTHER = "glm-5.2"

_PASSING_EVAL = {
    "baseline": {"cost_per_success": 100},
    "candidate": {"cost_per_success": 95},
    "deltas": {"pass_rate": 0.05, "cost_per_success": 5},
}
_REGRESSING_EVAL = {
    "baseline": {"cost_per_success": 100},
    "candidate": {"cost_per_success": 120},
    "deltas": {"pass_rate": -0.10, "cost_per_success": 20},
}


class _FakeExecutor:
    async def execute(self, workflow, initial_vars=None, triggered_by="manual"):
        return types.SimpleNamespace(
            status=types.SimpleNamespace(value="completed"),
            execution_id="exec-fake")


class _FakeHarness:
    def __init__(self, scheduler):
        self.workflow_scheduler = scheduler
        self.registry = {MODEL: object(), OTHER: object()}


@pytest.fixture
def env(monkeypatch, tmp_path):
    scheduler = WorkflowSchedulerEngine(
        executor=_FakeExecutor(), storage_path=str(tmp_path / "schedules"))
    harness = _FakeHarness(scheduler)
    monkeypatch.setattr(routes_scheduler, "get_harness", lambda: harness)
    proposals = tmp_path / "proposals"
    proposals.mkdir()
    monkeypatch.setattr(routes_scheduler, "_PROPOSALS_DIR", proposals)
    suite = tmp_path / "suite.json"
    suite.write_text(json.dumps({"name": "flash-opt-suite",
                                 "version": "1.2", "tasks": []}),
                     encoding="utf-8")
    monkeypatch.setattr(routes_scheduler, "_FLASH_OPT_SUITE", suite)
    monkeypatch.setenv("MODEL_PROFILES_DIR", str(tmp_path / "profiles"))
    profiles.clear_cache()
    app = Flask("test_profile_loop_status")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {"data_dir": tmp_path / "data"}
    register_routes(app)
    yield {"client": app.test_client(), "root": tmp_path,
           "proposals": proposals}
    profiles.clear_cache()


def _write_profile(root, model, version=None):
    d = root / "profiles"
    d.mkdir(exist_ok=True)
    data = {"model_id": model}
    if version is not None:
        data["version"] = version
    (d / f"{model}.json").write_text(json.dumps(data), encoding="utf-8")


def _write_baseline(root, model, stamp, pass_rate=0.8, suite_version=None):
    d = root / "eval_runs"
    d.mkdir(exist_ok=True)
    report = {"pass_rate": pass_rate}
    if suite_version is not None:
        report["suite_version"] = suite_version
    (d / f"{stamp}_{model}.json").write_text(
        json.dumps(report), encoding="utf-8")


def _write_patch(proposals, stamp, model, eval_=None):
    (proposals / f"{stamp}-{model}.patch.json").write_text(
        json.dumps({"changes": []}), encoding="utf-8")
    if eval_ is not None:
        (proposals / f"{stamp}-{model}.eval.json").write_text(
            json.dumps(eval_), encoding="utf-8")


def _write_adoption(root, patch_name):
    d = root / "profile_adoptions"
    d.mkdir(exist_ok=True)
    (d / "adoptions.jsonl").write_text(
        json.dumps({"patch_file": patch_name}) + "\n", encoding="utf-8")


def _cards(env):
    data = env["client"].get("/api/profile-loop/status").get_json()
    assert data["ok"] is True
    return data["models"]


def _card(env, model=MODEL):
    return next(c for c in _cards(env) if c["model"] == model)


class TestProfileLoopStatus:
    def test_no_evidence_shows_unprofiled_cards(self, env):
        # Models with zero loop evidence still get a card — the dashboard
        # exists to show which models haven't started the loop.
        cards = _cards(env)
        assert len(cards) == 2  # both registered models
        assert all(c["stage"] == "unprofiled" for c in cards)
        assert all(c["next_action"]["kind"] == "run_baseline"
                   for c in cards)

    def test_baseline_only(self, env):
        _write_baseline(env["root"], MODEL, "20260801_120000",
                        pass_rate=0.75, suite_version="1.2")
        card = _card(env)
        assert card["stage"] == "baseline"
        assert card["profile_version"] is None
        assert card["pending_patch"] is None
        assert card["evidence"]["baseline_runs"] == 1
        last = card["evidence"]["last_baseline"]
        assert last["ts"] == "2026-08-01T12:00:00Z"
        assert last["pass_rate"] == 0.75
        assert last["suite_version"] == "1.2"
        assert card["next_action"]["kind"] == "run_optimize"

    def test_unprofiled_with_patch_on_record(self, env):
        # A proposal exists but no profile and no baseline yet.
        _write_patch(env["proposals"], "20260801_120000", MODEL)
        card = _card(env)
        assert card["stage"] == "unprofiled"
        assert card["profile_version"] is None
        assert card["next_action"]["kind"] == "run_baseline"

    def test_pending_patch_outranks_missing_profile(self, env):
        # Regression (deepseek-v4-pro, 2026-08-14): a model with baselines
        # and a pending patch but NO live profile file (never adopted) must
        # be "proposed" (evaluate the patch) — not stuck at "baseline"
        # suggesting "Run optimizer" no matter how many patches it has.
        _write_baseline(env["root"], MODEL, "20260801_120000",
                        pass_rate=0.75, suite_version="1.2")
        _write_patch(env["proposals"], "20260802_120000", MODEL)
        card = _card(env)
        assert card["stage"] == "proposed"
        assert card["profile_version"] is None
        assert card["pending_patch"]["name"] == \
            f"20260802_120000-{MODEL}.patch.json"
        assert card["next_action"]["kind"] == "evaluate"

    def test_pending_patch_needs_evaluation(self, env):
        _write_profile(env["root"], MODEL, version=2)
        _write_patch(env["proposals"], "20260801_120000", MODEL)
        card = _card(env)
        assert card["stage"] == "proposed"
        assert card["profile_version"] == 2
        pending = card["pending_patch"]
        assert pending["name"] == f"20260801_120000-{MODEL}.patch.json"
        assert pending["verdict"] == "pending"
        assert card["next_action"]["kind"] == "evaluate"

    def test_adopt_verdict(self, env):
        _write_profile(env["root"], MODEL, version=2)
        _write_patch(env["proposals"], "20260801_120000", MODEL,
                     eval_=_PASSING_EVAL)
        card = _card(env)
        assert card["stage"] == "proposed"
        assert card["pending_patch"]["verdict"] == "adopt"
        assert card["next_action"]["kind"] == "adopt"

    def test_reject_verdict_waits(self, env):
        _write_profile(env["root"], MODEL, version=2)
        _write_patch(env["proposals"], "20260801_120000", MODEL,
                     eval_=_REGRESSING_EVAL)
        card = _card(env)
        assert card["pending_patch"]["verdict"] == "reject"
        assert card["next_action"]["kind"] == "wait"
        assert card["next_action"]["reason"]

    def test_adopted_patch_is_optimized(self, env):
        _write_profile(env["root"], MODEL, version=3)
        patch = f"20260801_120000-{MODEL}.patch.json"
        _write_patch(env["proposals"], "20260801_120000", MODEL,
                     eval_=_PASSING_EVAL)
        _write_adoption(env["root"], patch)
        card = _card(env)
        assert card["stage"] == "optimized"
        assert card["pending_patch"] is None
        assert card["next_action"]["kind"] == "wait"

    def test_suite_version_mismatch_reruns_baseline(self, env):
        # Report predates suite_version recording -> inferred "1.0",
        # current suite is "1.2" -> re-baseline, whatever the stage.
        _write_profile(env["root"], MODEL, version=2)
        _write_baseline(env["root"], MODEL, "20260801_120000")
        card = _card(env)
        last = card["evidence"]["last_baseline"]
        assert last["suite_version"] == "1.0"
        assert card["suite_version_current"] == "1.2"
        assert card["next_action"]["kind"] == "run_baseline"
        assert "suite changed" in card["next_action"]["reason"]

    def test_profilev_suffix_and_other_models_ignored(self, env):
        # A <stamp>_<model>_profilev2.json report counts; a report for
        # a model whose name merely ENDS with <model> does not.
        runs = env["root"] / "eval_runs"
        runs.mkdir()
        (runs / f"20260801_120000_{MODEL}_profilev2.json").write_text(
            json.dumps({"pass_rate": 0.5, "suite_version": "1.2"}),
            encoding="utf-8")
        (runs / f"20260802_120000_x-{MODEL}.json").write_text(
            json.dumps({"pass_rate": 0.9}), encoding="utf-8")
        card = _card(env)
        assert card["evidence"]["baseline_runs"] == 1
        assert card["evidence"]["last_baseline"]["pass_rate"] == 0.5

    def test_cards_ordered_action_first(self, env):
        # OTHER is optimized (wait); MODEL has an adoptable patch.
        _write_profile(env["root"], OTHER, version=1)
        _write_profile(env["root"], MODEL, version=2)
        _write_patch(env["proposals"], "20260801_120000", MODEL,
                     eval_=_PASSING_EVAL)
        cards = _cards(env)
        assert [c["model"] for c in cards] == [MODEL, OTHER]
        assert cards[0]["next_action"]["kind"] == "adopt"
        assert cards[1]["next_action"]["kind"] == "wait"

    def test_card_shape(self, env):
        _write_profile(env["root"], MODEL, version=1)
        card = _card(env)
        assert set(card.keys()) == {
            "model", "profile_version", "stage", "suite_version_current",
            "evidence", "pending_patch", "next_action"}
        assert set(card["evidence"].keys()) == {
            "last_baseline", "baseline_runs"}
        assert set(card["next_action"].keys()) == {
            "kind", "label", "reason"}


class TestJobRunDelete:
    def _write_log(self, root, records):
        lines = [json.dumps(r) for r in records]
        (root / "job_runs.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def test_delete_rewrites_log_without_record(self, env):
        self._write_log(env["root"], [
            {"ts": "2026-08-01T10:00:00", "execution_id": "exec-1"},
            {"ts": "2026-08-02T10:00:00", "execution_id": "exec-2"},
        ])
        resp = env["client"].delete("/api/job-runs/exec-1")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        from model_harness.workflow import job_runs as jr
        remaining = jr.load_job_runs(env["root"])
        assert [r["execution_id"] for r in remaining] == ["exec-2"]
        # A second delete finds nothing -> 404.
        resp = env["client"].delete("/api/job-runs/exec-1")
        assert resp.status_code == 404

    def test_delete_unknown_404_log_untouched(self, env):
        self._write_log(env["root"], [
            {"ts": "2026-08-01T10:00:00", "execution_id": "exec-1"},
        ])
        before = (env["root"] / "job_runs.jsonl").read_text(
            encoding="utf-8")
        resp = env["client"].delete("/api/job-runs/nope")
        assert resp.status_code == 404
        assert (env["root"] / "job_runs.jsonl").read_text(
            encoding="utf-8") == before

    def test_delete_missing_log_404(self, env):
        resp = env["client"].delete("/api/job-runs/exec-1")
        assert resp.status_code == 404
