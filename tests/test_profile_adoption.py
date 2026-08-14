"""Tests for Stage C of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md) — human-gated
adoption of a proposal patch:

  - evals/proposal_eval.check_visible_gates: pass_rate tolerance,
    cost-rise > 15% rejection, null/0 skips
  - evals/proposal_eval.run_heldout_check: budget skip, baseline
    recorded then enforced, tolerance
  - evals/proposal_eval.adopt_proposal: no-eval rejection, profile merge,
    adoptions.jsonl record
  - POST /api/profile-proposals/<name>/adopt: 200/400/404/409 mapping,
    bad-name rejection

All offline: the suite runner is always a fake (run_suite_fn for the
unit tests, a monkeypatched run_suite_subprocess for the route tests).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.evals import proposal_eval
from model_harness.evals.proposal_eval import (
    AdoptionRejected,
    adopt_proposal,
    check_visible_gates,
)
from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes

MODEL = "deepseek-v4-flash"
PATCH_NAME = f"20260812_000000-{MODEL}.patch.json"


# ── Fixtures / helpers ───────────────────────────────────────────

def _write_suite(tmp_path: Path) -> Path:
    """Two visible + one heldout demo tasks (same shape as
    test_proposal_eval's suite)."""
    def task(tid, split=None):
        t = {
            "id": tid,
            "query": f"Say hello for {tid}",
            "required_substrings": ["hello"],
            "max_steps": 2,
            "max_tokens": 500,
            "demo": {"responses": [{"text": "FINAL_ANSWER: hello"}]},
        }
        if split:
            t["split"] = split
        return t

    path = tmp_path / "suite.json"
    path.write_text(json.dumps({
        "name": "profile-adoption-test-suite",
        "version": "1.0",
        "tasks": [task("v1"), task("v2", "visible"), task("h1", "heldout")],
    }), encoding="utf-8")
    return path


def _report(pass_rate, tokens=100):
    passed = round(pass_rate * 2)
    return {
        "suite_name": "profile-adoption-test-suite",
        "total_tasks": 2,
        "passed_tasks": passed,
        "pass_rate": pass_rate,
        "judge": {"graded": 0, "parse_failures": 0, "mean_score": None},
        "cost_per_success": {
            "metric": "tokens",
            "tokens_per_pass": tokens / passed if passed else None,
            "total_tokens": tokens,
        },
        "trajectory": {"mean_efficiency": 0.8},
        "totals": {"tokens": tokens, "steps": 4, "wall_time_sec": 1.0},
    }


def _runner(pass_rate):
    def fake(suite_path, subject, pdir, split="visible"):
        return _report(pass_rate)
    return fake


def _write_patch(proposals: Path, patch: dict, name: str = PATCH_NAME) -> Path:
    path = proposals / name
    path.write_text(json.dumps(patch), encoding="utf-8")
    return path


def _write_eval(patch_path: Path, base_rate, cand_rate,
                base_cost=1000.0, cand_cost=1000.0, judge=None) -> Path:
    eval_path = patch_path.with_name(
        patch_path.name.replace(".patch.json", ".eval.json"))
    eval_path.write_text(json.dumps({
        "subject_model_id": MODEL,
        "baseline": {"pass_rate": base_rate, "judge_mean": judge,
                     "cost_per_success": base_cost, "total_tokens": 1000,
                     "mean_efficiency": 1.0},
        "candidate": {"pass_rate": cand_rate, "judge_mean": judge,
                      "cost_per_success": cand_cost, "total_tokens": 1000,
                      "mean_efficiency": 1.0},
        "deltas": {"pass_rate": round(cand_rate - base_rate, 4),
                   "judge_mean": None,
                   "cost_per_success": cand_cost - base_cost,
                   "total_tokens": 0, "mean_efficiency": 0.0},
    }), encoding="utf-8")
    return eval_path


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated dirs: live profiles, proposals, DATA_DIR, budget store."""
    monkeypatch.setenv("BUDGET_ESTIMATES_DIR", str(tmp_path / "budget"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / f"{MODEL}.json").write_text(json.dumps({
        "model_id": MODEL,
        "version": 1,
        "temperature": 0.7,
        "mode_addenda": {"explore": "keep me"},
    }), encoding="utf-8")
    monkeypatch.setenv("MODEL_PROFILES_DIR", str(profiles_dir))
    proposals = tmp_path / "proposals"
    proposals.mkdir()
    return SimpleNamespace(
        tmp=tmp_path,
        profiles_dir=profiles_dir,
        proposals=proposals,
        data_dir=tmp_path / "data",
        suite=_write_suite(tmp_path),
    )


def _profile(env) -> dict:
    return json.loads(
        (env.profiles_dir / f"{MODEL}.json").read_text(encoding="utf-8"))


def _adoptions(env) -> list[dict]:
    path = env.data_dir / "profile_adoptions" / "adoptions.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line]


# ── Visible-split gates ──────────────────────────────────────────

class TestVisibleGates:
    def test_no_comparison_fails(self):
        assert check_visible_gates({"skipped": "budget"})
        assert check_visible_gates({"error": "boom"})

    def test_pass_rate_regression_within_tolerance_passes(self):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "cost_per_success": 100},
            "candidate": {"pass_rate": 0.4995, "cost_per_success": 100},
        })
        assert failures == []

    def test_pass_rate_regression_fails(self):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "cost_per_success": 100},
            "candidate": {"pass_rate": 0.4, "cost_per_success": 100},
        })
        assert any("pass_rate" in f for f in failures)

    def test_cost_rise_over_15pct_fails(self):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "cost_per_success": 1000},
            "candidate": {"pass_rate": 0.5, "cost_per_success": 1200},
        })
        assert any("cost_per_success" in f for f in failures)

    def test_cost_rise_within_15pct_passes(self):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "cost_per_success": 1000},
            "candidate": {"pass_rate": 0.5, "cost_per_success": 1149},
        })
        assert failures == []

    @pytest.mark.parametrize("base_cost", [None, 0])
    def test_cost_check_skipped_when_null_or_zero(self, base_cost):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "cost_per_success": base_cost},
            "candidate": {"pass_rate": 0.5, "cost_per_success": 99999},
        })
        assert failures == []

    def test_judge_mean_carries_no_gate(self):
        failures = check_visible_gates({
            "baseline": {"pass_rate": 0.5, "judge_mean": 4.5,
                         "cost_per_success": 100},
            "candidate": {"pass_rate": 0.5, "judge_mean": None,
                          "cost_per_success": 100},
        })
        assert failures == []


# ── adopt_proposal (unit, injected runner) ───────────────────────

class TestAdoptProposal:
    def test_success_merges_profile_and_logs(self, env):
        patch = _write_patch(env.proposals, {
            "version": 2,
            "temperature": 0.2,
            "mode_addenda": {"plan": "be systematic"},
        })
        _write_eval(patch, 0.5, 0.6, base_cost=1000, cand_cost=900)

        out = adopt_proposal(
            patch, MODEL, suite_path=env.suite, run_suite_fn=_runner(0.8))

        assert out["ok"] is True
        assert out["profile_version"] == 2
        assert out["heldout"] == "baseline_recorded"
        assert out["eval_deltas"]["pass_rate"] == 0.1

        profile = _profile(env)
        assert profile["version"] == 2
        assert profile["temperature"] == 0.2
        # Field-level merge keeps sibling nested keys.
        assert profile["mode_addenda"] == {
            "explore": "keep me", "plan": "be systematic"}

        # Held-out baseline stored from the PRE-PATCH arm (both arms
        # return 0.8 with this runner, so the stored bar equals the
        # candidate's here — the arm-aware tests below pin the source).
        baseline = json.loads(
            (env.data_dir / "profile_adoptions"
             / f"heldout-baseline-{MODEL}.json").read_text(encoding="utf-8"))
        assert baseline["pass_rate"] == 0.8
        assert baseline["recorded_from"] == PATCH_NAME

        records = _adoptions(env)
        assert len(records) == 1
        rec = records[0]
        assert rec["model"] == MODEL
        assert rec["patch_file"] == PATCH_NAME
        assert rec["from_version"] == 1
        assert rec["to_version"] == 2
        assert rec["eval_deltas"]["cost_per_success"] == -100
        assert rec["heldout"]["status"] == "baseline_recorded"
        assert rec["ts"]

    def test_no_eval_rejected(self, env):
        patch = _write_patch(env.proposals, {"version": 2})
        with pytest.raises(AdoptionRejected) as exc:
            adopt_proposal(
                patch, MODEL, suite_path=env.suite, run_suite_fn=_runner(1.0))
        assert exc.value.payload["error"] == \
            "no evaluation; run auto-evaluate first"
        assert _profile(env)["version"] == 1
        assert _adoptions(env) == []

    def test_visible_gate_rejected_with_deltas(self, env):
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.3)
        with pytest.raises(AdoptionRejected) as exc:
            adopt_proposal(
                patch, MODEL, suite_path=env.suite, run_suite_fn=_runner(1.0))
        payload = exc.value.payload
        assert payload["error"] == "visible-split gate failed"
        assert payload["deltas"]["pass_rate"] == -0.2
        assert _profile(env)["version"] == 1
        assert _adoptions(env) == []

    def test_heldout_budget_skip_rejected(self, env):
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)

        def forbidden(*a, **k):
            raise AssertionError("held-out run must not pass the budget gate")

        with pytest.raises(AdoptionRejected) as exc:
            adopt_proposal(
                patch, MODEL, suite_path=env.suite, heldout_budget_usd=0.0,
                run_suite_fn=forbidden)
        payload = exc.value.payload
        assert payload["error"] == "heldout_skipped_budget"
        assert payload["estimate"]["cost_usd"] > 0
        assert _profile(env)["version"] == 1

    def test_heldout_baseline_recorded_then_enforced(self, env):
        # First adoption records the baseline (candidate held-out 0.8).
        patch1 = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch1, 0.5, 0.6)
        out = adopt_proposal(
            patch1, MODEL, suite_path=env.suite, run_suite_fn=_runner(0.8))
        assert out["heldout"] == "baseline_recorded"

        # Second proposal: held-out 0.5 regresses vs the 0.8 baseline.
        patch2 = _write_patch(env.proposals, {"version": 3},
                              name=f"20260813_000000-{MODEL}.patch.json")
        _write_eval(patch2, 0.6, 0.7)
        with pytest.raises(AdoptionRejected) as exc:
            adopt_proposal(
                patch2, MODEL, suite_path=env.suite, run_suite_fn=_runner(0.5))
        payload = exc.value.payload
        assert payload["error"] == "held-out gate failed"
        assert payload["heldout"]["baseline_pass_rate"] == 0.8
        assert payload["heldout"]["candidate_pass_rate"] == 0.5
        assert _profile(env)["version"] == 2

        # Same proposal with a held-out result inside tolerance passes.
        out = adopt_proposal(
            patch2, MODEL, suite_path=env.suite, run_suite_fn=_runner(0.7995))
        assert out["heldout"] == "passed"
        assert _profile(env)["version"] == 3
        assert len(_adoptions(env)) == 2

    def test_invalid_patch_raises(self, env):
        patch = _write_patch(env.proposals, {"unknown_field": 1})
        _write_eval(patch, 0.5, 0.6)
        with pytest.raises(proposal_eval.ProposalPatchError):
            adopt_proposal(
                patch, MODEL, suite_path=env.suite, run_suite_fn=_runner(1.0))

    def _arm_runner(self, baseline_rate, candidate_rate):
        """Distinguishes gate arms by the profile version in the dir the
        gate runs against: the candidate dir carries the PATCHED profile
        (version > the live v1); the baseline arm runs the live dir."""
        def fake(suite_path, subject, pdir, split="visible"):
            data = json.loads(
                (Path(pdir) / f"{MODEL}.json").read_text(encoding="utf-8"))
            version = data.get("version")
            rate = candidate_rate \
                if isinstance(version, int) and version > 1 \
                else baseline_rate
            return _report(rate)
        return fake

    def test_first_adoption_measures_prepatch_baseline(self, env):
        # The blind bar (deepseek-v4-pro, 2026-08-14): the first held-out
        # run used to RECORD the candidate as the baseline. Now it runs
        # both arms and stores the PRE-PATCH rate as the bar, comparing
        # the candidate against it.
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)
        out = adopt_proposal(
            patch, MODEL, suite_path=env.suite,
            run_suite_fn=self._arm_runner(0.7, 0.9))
        assert out["ok"] is True
        assert out["heldout"] == "baseline_recorded"  # compared AND passed
        stored = json.loads(
            (env.data_dir / "profile_adoptions"
             / f"heldout-baseline-{MODEL}.json").read_text(encoding="utf-8"))
        assert stored["pass_rate"] == 0.7  # the pre-patch arm, NOT 0.9
        rec = _adoptions(env)[-1]
        assert rec["heldout"]["baseline_pass_rate"] == 0.7
        assert rec["heldout"]["candidate_pass_rate"] == 0.9

    def test_first_adoption_regression_rejected(self, env):
        # First gate run with the candidate BELOW the measured pre-patch
        # bar -> rejected like any regression; the measured baseline is
        # still stored (the bar survives for the next attempt), and the
        # live profile is untouched.
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)
        with pytest.raises(AdoptionRejected) as exc:
            adopt_proposal(
                patch, MODEL, suite_path=env.suite,
                run_suite_fn=self._arm_runner(0.9, 0.7))
        payload = exc.value.payload
        assert payload["error"] == "held-out gate failed"
        assert payload["heldout"]["baseline_pass_rate"] == 0.9
        assert payload["heldout"]["candidate_pass_rate"] == 0.7
        stored = json.loads(
            (env.data_dir / "profile_adoptions"
             / f"heldout-baseline-{MODEL}.json").read_text(encoding="utf-8"))
        assert stored["pass_rate"] == 0.9
        assert _profile(env)["version"] == 1
        assert _adoptions(env) == []


# ── POST /api/profile-proposals/<name>/adopt ─────────────────────

@pytest.fixture
def client(env, monkeypatch):
    monkeypatch.setattr(routes_scheduler, "_PROPOSALS_DIR", env.proposals)
    monkeypatch.setattr(proposal_eval, "DEFAULT_SUITE_PATH", env.suite)
    monkeypatch.setattr(
        proposal_eval, "run_suite_subprocess", _runner(0.8))
    app = Flask("test_profile_adoption")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": env.data_dir,
        "prompts_dir": env.tmp / "prompts",
        "responses_dir": env.tmp / "responses",
        "log_dir": env.tmp / "logs",
    }
    register_routes(app)
    return app.test_client()


class TestAdoptRoute:
    def _post(self, client, name=PATCH_NAME, body=None):
        return client.post(
            f"/api/profile-proposals/{name}/adopt",
            json=body if body is not None else {})

    def test_success(self, client, env):
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)
        res = self._post(client)
        assert res.status_code == 200
        data = res.get_json()
        assert data["ok"] is True
        assert data["profile_version"] == 2
        assert data["heldout"] == "baseline_recorded"
        assert _profile(env)["version"] == 2
        assert len(_adoptions(env)) == 1

    def test_adoption_supersedes_sibling_patches(self, client, env,
                                                 monkeypatch):
        # Regression (deepseek-v4-pro, 2026-08-14): adopting the newest
        # patch used to leave older duplicate proposals pending, so the
        # loop card kept offering "Evaluate patch" on a stale sibling.
        # Pin the scheduler (the supersede hook derives data_dir from it,
        # same as the dismiss route) to this test's data dir.
        class _WS:
            storage_path = str(env.data_dir / "schedules")

        monkeypatch.setattr(routes_scheduler, "_scheduler",
                            lambda: _WS())
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)
        sibling_name = f"20260811_000000-{MODEL}.patch.json"
        sibling = _write_patch(env.proposals, {"version": 1},
                               name=sibling_name)
        _write_eval(sibling, 0.5, 0.6)

        res = self._post(client)
        assert res.status_code == 200
        data = res.get_json()
        assert data["superseded"] == [sibling_name]

        # the sibling is in limbo with the adoption as the reason
        dismissals = (env.data_dir / "profile_adoptions"
                      / "dismissals.jsonl").read_text("utf-8")
        assert sibling_name in dismissals
        assert f"superseded by adoption of {PATCH_NAME}" in dismissals

        # and the loop card no longer offers to evaluate it
        from model_harness.web.routes_scheduler import (
            _loop_status_cards,
        )
        cards = _loop_status_cards(
            [MODEL], env.data_dir, env.proposals, env.suite)
        assert cards[0]["pending_patch"] is None
        assert cards[0]["stage"] == "optimized"
        assert cards[0]["next_action"]["kind"] == "wait"

    def test_no_eval_409(self, client, env):
        _write_patch(env.proposals, {"version": 2})
        res = self._post(client)
        assert res.status_code == 409
        assert res.get_json()["error"] == \
            "no evaluation; run auto-evaluate first"

    def test_visible_gate_failure_409(self, client, env):
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.3)
        res = self._post(client)
        assert res.status_code == 409
        data = res.get_json()
        assert data["error"] == "visible-split gate failed"
        assert data["deltas"]["pass_rate"] == -0.2

    def test_budget_skip_409(self, client, env, monkeypatch):
        patch = _write_patch(env.proposals, {"version": 2})
        _write_eval(patch, 0.5, 0.6)
        monkeypatch.setattr(
            proposal_eval, "run_suite_subprocess",
            lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("must not run past the budget gate")))
        res = self._post(client, body={"heldout_budget_usd": 0})
        assert res.status_code == 409
        data = res.get_json()
        assert data["error"] == "heldout_skipped_budget"
        assert data["estimate"]["cost_usd"] > 0

    def test_missing_patch_404(self, client):
        res = self._post(client)
        assert res.status_code == 404

    def test_invalid_patch_400(self, client, env):
        patch = _write_patch(env.proposals, {"unknown_field": 1})
        _write_eval(patch, 0.5, 0.6)
        res = self._post(client)
        assert res.status_code == 400

    @pytest.mark.parametrize("name", [
        "20260812_000000-deepseek-v4-flash.md",          # not a patch
        "20260812_000000-deepseek-v4-flash.eval.json",   # eval, not patch
        "bad..name.patch.json",                          # traversal marker
        "bad name.patch.json",                           # invalid chars
    ])
    def test_bad_names_400(self, client, name):
        res = self._post(client, name=name)
        assert res.status_code == 400

    def test_subject_model_id_mismatch_400(self, client, env):
        # Name says deepseek-v4-flash; the patch body disagrees.
        patch = _write_patch(env.proposals,
                             {"model_id": "other-model", "version": 2})
        _write_eval(patch, 0.5, 0.6)
        res = self._post(client)
        assert res.status_code == 400
        assert "does not match subject" in res.get_json()["error"]
