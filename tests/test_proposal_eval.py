"""Tests for the optional proposal auto-evaluation (Stage B of
docs/plan/model-profile-optimization-loop-2026-08-11.md):

  - evals/proposal_eval.py: patch validation (fail-closed), temp-dir
    isolation, budget-gate skip, comparison artifact shape, md append
  - run_evals.py --split flag (demo mode)
  - workflow/profile_job.maybe_evaluate_proposal: toggle off/on, error
    artifact on failure
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run_evals
from model_harness.evals import proposal_eval
from model_harness.evals.proposal_eval import (
    ProposalPatchError,
    append_comparison_md,
    evaluate_proposal,
    validate_patch,
)
from model_harness.workflow.profile_job import maybe_evaluate_proposal

MODEL = "deepseek-v4-flash"


# ── Fixtures ─────────────────────────────────────────────────────

def _write_suite(tmp_path: Path) -> Path:
    """Two visible + one heldout demo tasks (all scripted to pass)."""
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
        "name": "proposal-eval-test-suite",
        "version": "1.0",
        "tasks": [task("v1"), task("v2", "visible"), task("h1", "heldout")],
    }), encoding="utf-8")
    return path


def _write_profiles(tmp_path: Path) -> Path:
    """Live profiles dir with a current profile for MODEL."""
    pdir = tmp_path / "profiles"
    pdir.mkdir()
    (pdir / f"{MODEL}.json").write_text(json.dumps({
        "model_id": MODEL,
        "version": 1,
        "temperature": 0.7,
        "mode_addenda": {"explore": "keep me"},
    }), encoding="utf-8")
    return pdir


def _write_patch(tmp_path: Path, patch: dict) -> Path:
    path = tmp_path / "20260812_000000-test.patch.json"
    path.write_text(json.dumps(patch), encoding="utf-8")
    return path


def _report(pass_rate, tokens):
    passed = round(pass_rate * 2)
    return {
        "suite_name": "proposal-eval-test-suite",
        "total_tasks": 2,
        "passed_tasks": passed,
        "pass_rate": pass_rate,
        "judge": {"graded": 2, "parse_failures": 0, "mean_score": 4.0},
        "cost_per_success": {
            "metric": "tokens",
            "tokens_per_pass": tokens / passed if passed else None,
            "total_tokens": tokens,
        },
        "trajectory": {"mean_efficiency": 0.8},
        "totals": {"tokens": tokens, "steps": 4, "wall_time_sec": 1.0},
    }


@pytest.fixture(autouse=True)
def _isolated_budget_store(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDGET_ESTIMATES_DIR", str(tmp_path / "budget"))
    monkeypatch.delenv("PROFILE_OPTIMIZE_AUTO_EVALUATE", raising=False)


# ── Patch validation ─────────────────────────────────────────────

class TestPatchValidation:
    def test_merge_shape_ok(self, tmp_path):
        path = _write_patch(tmp_path, {"temperature": 0.2, "version": 2})
        mode, fields = validate_patch(path, MODEL)
        assert mode == "merge"
        assert fields["temperature"] == 0.2

    def test_replace_shape_ok(self, tmp_path):
        path = _write_patch(tmp_path, {
            "op": "replace_profile",
            "profile": {"model_id": MODEL, "version": 2, "notes": "x"},
        })
        mode, fields = validate_patch(path, MODEL)
        assert mode == "replace"
        assert fields["version"] == 2

    @pytest.mark.parametrize("patch", [
        {"temperature": "hot"},                       # wrong type
        {"version": True},                            # bool is not int
        {"unknown_field": 1},                         # unknown key
        {"model_id": "other-model"},                  # subject mismatch
        {"agent": {"max_steps": 0}},                  # non-positive
        {"agent": {"temperature": 1}},                # bad agent key
        {"mode_addenda": {"plan": 5}},                # non-str value
        {"op": "delete_profile"},                     # unknown op
        {"op": "replace_profile"},                    # missing profile
        {},                                           # empty merge
    ])
    def test_bad_shapes_fail_closed(self, tmp_path, patch):
        path = _write_patch(tmp_path, patch)
        with pytest.raises(ProposalPatchError):
            validate_patch(path, MODEL)

    def test_non_object_and_missing_file_fail_closed(self, tmp_path):
        path = tmp_path / "x.patch.json"
        path.write_text("[1, 2]", encoding="utf-8")
        with pytest.raises(ProposalPatchError):
            validate_patch(path, MODEL)
        with pytest.raises(ProposalPatchError):
            validate_patch(tmp_path / "missing.patch.json", MODEL)


# ── evaluate_proposal ────────────────────────────────────────────

class TestEvaluateProposal:
    def test_budget_gate_skips_before_running(self, tmp_path):
        profiles_dir = _write_profiles(tmp_path)
        suite = _write_suite(tmp_path)
        patch = _write_patch(tmp_path, {"temperature": 0.2})

        def forbidden(*a, **k):
            raise AssertionError("suite must not run past the budget gate")

        out = evaluate_proposal(
            patch, MODEL, profiles_dir=profiles_dir, suite_path=suite,
            budget_usd=0.0, run_suite_fn=forbidden)
        assert out["skipped"] == "budget"
        assert "estimate" in out
        eval_json = json.loads((tmp_path / "20260812_000000-test.eval.json")
                               .read_text(encoding="utf-8"))
        assert eval_json["skipped"] == "budget"

    def test_comparison_artifact_and_isolation(self, tmp_path):
        profiles_dir = _write_profiles(tmp_path)
        live_before = (profiles_dir / f"{MODEL}.json").read_text()
        suite = _write_suite(tmp_path)
        patch = _write_patch(tmp_path, {
            "temperature": 0.2,
            "version": 2,
            "mode_addenda": {"plan": "be systematic"},
        })
        seen = {}

        def fake_runner(suite_path, subject, pdir):
            pdir = Path(pdir)
            seen.setdefault("dirs", []).append(pdir)
            # Candidate dir must contain the merged profile while it exists.
            seen[pdir.name] = json.loads(
                (pdir / f"{MODEL}.json").read_text(encoding="utf-8"))
            return _report(0.5, 1000) if pdir == profiles_dir \
                else _report(1.0, 800)

        out = evaluate_proposal(
            patch, MODEL, profiles_dir=profiles_dir, suite_path=suite,
            budget_usd=100.0, run_suite_fn=fake_runner)

        # Baseline ran on the live dir; candidate on a different temp dir.
        assert seen["dirs"][0] == profiles_dir
        assert seen["dirs"][1] != profiles_dir
        candidate_profile = seen[seen["dirs"][1].name]
        assert candidate_profile["temperature"] == 0.2
        # Field-level merge keeps sibling nested keys.
        assert candidate_profile["mode_addenda"] == {
            "explore": "keep me", "plan": "be systematic"}
        # Live profile untouched.
        assert (profiles_dir / f"{MODEL}.json").read_text() == live_before

        assert out["n_tasks"] == 2  # visible split only
        assert out["baseline"]["pass_rate"] == 0.5
        assert out["candidate"]["pass_rate"] == 1.0
        assert out["deltas"]["pass_rate"] == 0.5
        assert out["deltas"]["total_tokens"] == -200
        assert "calibration_mean_ratio" in out["budget"]
        eval_json = json.loads((tmp_path / "20260812_000000-test.eval.json")
                               .read_text(encoding="utf-8"))
        assert eval_json["candidate"]["judge_mean"] == 4.0

    def test_replace_mode_writes_full_profile(self, tmp_path):
        profiles_dir = _write_profiles(tmp_path)
        suite = _write_suite(tmp_path)
        patch = _write_patch(tmp_path, {
            "op": "replace_profile",
            "profile": {"model_id": MODEL, "version": 3},
        })
        seen = {}

        def fake_runner(suite_path, subject, pdir):
            if Path(pdir) != profiles_dir:
                seen["candidate"] = json.loads(
                    (Path(pdir) / f"{MODEL}.json").read_text())
            return _report(1.0, 100)

        evaluate_proposal(
            patch, MODEL, profiles_dir=profiles_dir, suite_path=suite,
            budget_usd=100.0, run_suite_fn=fake_runner)
        assert seen["candidate"] == {"model_id": MODEL, "version": 3}


# ── Markdown append ──────────────────────────────────────────────

class TestMarkdownAppend:
    def test_appends_comparison_table(self, tmp_path):
        md = tmp_path / "proposal.md"
        md.write_text("# Proposal\n", encoding="utf-8")
        comparison = {
            "baseline": {"pass_rate": 0.5, "judge_mean": 3.5,
                         "cost_per_success": 500, "mean_efficiency": 0.7,
                         "total_tokens": 1000},
            "candidate": {"pass_rate": 1.0, "judge_mean": 4.0,
                          "cost_per_success": 400, "mean_efficiency": 0.8,
                          "total_tokens": 800},
            "deltas": {"pass_rate": 0.5, "judge_mean": 0.5,
                       "cost_per_success": -100, "mean_efficiency": 0.1,
                       "total_tokens": -200},
            "budget": {"calibration_mean_ratio": None},
        }
        append_comparison_md(md, comparison)
        text = md.read_text(encoding="utf-8")
        assert "| pass_rate | 0.5 | 1 | 0.5 |" in text
        assert "uncalibrated" in text

    def test_missing_md_or_no_comparison_is_noop(self, tmp_path):
        append_comparison_md(tmp_path / "nope.md", {"baseline": {}})
        md = tmp_path / "proposal.md"
        md.write_text("# Proposal\n", encoding="utf-8")
        append_comparison_md(md, {"skipped": "budget"})
        assert md.read_text(encoding="utf-8") == "# Proposal\n"


# ── run_evals --split flag ───────────────────────────────────────

class TestSplitFlag:
    def test_visible_split_filters_tasks(self, tmp_path, capsys):
        suite = _write_suite(tmp_path)
        rc = run_evals.main(
            ["--demo", "--suite", str(suite), "--split", "visible",
             "--output", "json"])
        report = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert report["total_tasks"] == 2
        assert {t["id"] for t in report["tasks"]} == {"v1", "v2"}

    def test_default_all_preserves_behavior(self, tmp_path, capsys):
        suite = _write_suite(tmp_path)
        rc = run_evals.main(
            ["--demo", "--suite", str(suite), "--output", "json"])
        report = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert report["total_tasks"] == 3


# ── Workflow toggle ──────────────────────────────────────────────

class TestToggle:
    def test_toggle_off_is_noop(self, tmp_path):
        assert maybe_evaluate_proposal({}) is None
        assert maybe_evaluate_proposal({"auto_evaluate": False}) is None
        assert maybe_evaluate_proposal({"auto_evaluate": "0"}) is None

    def test_env_default_enables(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PROFILE_OPTIMIZE_AUTO_EVALUATE", "1")
        patch = tmp_path / "missing.patch.json"
        out = maybe_evaluate_proposal({
            "subject_model_id": MODEL,
            "proposal_patch_path": str(patch),
        })
        # Toggle on but patch missing → fail-open error artifact.
        assert out == tmp_path / "missing.eval.json"
        assert "error" in json.loads(out.read_text(encoding="utf-8"))

    def test_missing_patch_writes_error_artifact(self, tmp_path):
        patch = tmp_path / "x.patch.json"
        out = maybe_evaluate_proposal({
            "auto_evaluate": True,
            "subject_model_id": MODEL,
            "proposal_patch_path": str(patch),
        })
        data = json.loads(out.read_text(encoding="utf-8"))
        assert "patch file missing" in data["error"]

    def test_invalid_patch_writes_error_artifact(self, tmp_path):
        patch = _write_patch(tmp_path, {"unknown_field": 1})
        out = maybe_evaluate_proposal({
            "auto_evaluate": "yes",
            "subject_model_id": MODEL,
            "proposal_patch_path": str(patch),
        })
        data = json.loads(out.read_text(encoding="utf-8"))
        assert "unknown profile field" in data["error"]

    def test_success_appends_md(self, tmp_path, monkeypatch):
        patch = _write_patch(tmp_path, {"temperature": 0.2})
        md = tmp_path / "proposal.md"
        md.write_text("# Proposal\n", encoding="utf-8")
        comparison = {
            "baseline": {"pass_rate": 0.5},
            "candidate": {"pass_rate": 1.0},
            "deltas": {"pass_rate": 0.5},
            "budget": {"calibration_mean_ratio": 1.1},
        }
        monkeypatch.setattr(
            proposal_eval, "evaluate_proposal", lambda *a, **k: comparison)
        out = maybe_evaluate_proposal({
            "auto_evaluate": True,
            "subject_model_id": MODEL,
            "proposal_patch_path": str(patch),
            "proposal_md_path": str(md),
            "eval_budget_usd": "2.50",
        })
        assert out == tmp_path / "20260812_000000-test.eval.json"
        assert "| pass_rate | 0.5 | 1 | 0.5 |" in md.read_text()


class TestRepetitions:
    def test_aggregates_means_and_records_reps(self, tmp_path, monkeypatch):
        import model_harness.evals.proposal_eval as pe
        suite = _write_suite(tmp_path)
        profiles_dir = _write_profiles(tmp_path)
        patch = _write_patch(tmp_path, {"temperature": 0.1})
        calls = []
        def fake_runner(suite_path, subject, pdir):
            calls.append(str(pdir))
            i = len(calls)
            base = 0.5 if str(pdir) == str(profiles_dir) else 0.7
            return {
                "pass_rate": base + (0.0 if i % 2 else 0.1),
                "judge": {"mean_score": 4.0},
                "cost_per_success": {"tokens_per_pass": 100.0},
                "totals": {"tokens": 1000},
                "trajectory": {"mean_efficiency": 1.0},
            }
        from model_harness.evals import budget as _budget
        monkeypatch.setattr(_budget, "estimate_run", lambda *a, **k: {
            "cost_usd": 0.01, "tokens": 1, "seconds": 1,
            "safety_factor": 1.0, "observations": 9, "calibrated": True})
        monkeypatch.setattr(_budget, "calibration_report",
                            lambda *a, **k: {"mean_ratio": 1.0})
        out = pe.evaluate_proposal(
            patch, MODEL, profiles_dir=profiles_dir, suite_path=suite,
            budget_usd=10.0, repetitions=2, run_suite_fn=fake_runner)
        assert out["repetitions"] == 2
        assert len(calls) == 4  # 2 arms x 2 reps
        assert out["baseline"]["pass_rate"] == pytest.approx(0.55)
        assert out["candidate"]["pass_rate"] == pytest.approx(0.75)
        assert sorted(out["rep_pass_rates"]["baseline"]) ==             pytest.approx([0.5, 0.6])
        assert sorted(out["rep_pass_rates"]["candidate"]) ==             pytest.approx([0.7, 0.8])

    def test_budget_gate_scales_with_repetitions(self, tmp_path, monkeypatch):
        import model_harness.evals.proposal_eval as pe
        suite = _write_suite(tmp_path)
        profiles_dir = _write_profiles(tmp_path)
        patch = _write_patch(tmp_path, {"temperature": 0.1})
        from model_harness.evals import budget as _budget
        monkeypatch.setattr(_budget, "estimate_run", lambda *a, **k: {
            "cost_usd": 2.0, "tokens": 1, "seconds": 1,
            "safety_factor": 1.0, "observations": 9, "calibrated": True})
        monkeypatch.setattr(_budget, "calibration_report",
                            lambda *a, **k: {"mean_ratio": 1.0})
        called = []
        out = pe.evaluate_proposal(
            patch, MODEL, profiles_dir=profiles_dir, suite_path=suite,
            budget_usd=5.0, repetitions=2,
            run_suite_fn=lambda *a: called.append(a) or {})
        # 2.0 * 2 arms * 2 reps = 8.0 > 5.0 cap
        assert out["skipped"] == "budget"
        assert called == []
