"""
Budget estimator (model_harness.evals.budget) — Test Suite

Stage A of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md §5).

Covers:
  - cold start (uncalibrated, safety 2.0, seed constants/overrides)
  - EMA convergence over synthetic observation streams (α = 0.3)
  - safety-factor decay, the 1.3 floor before 10 observations, the 1.1
    asymptotic floor
  - estimate-vs-actual calibration ratios and calibration_report math
  - persistence round-trip via a tmp store dir
  - cost derivation from ProviderConfig rates
  - eval report persistence (save_eval_report filename + valid JSON)

All tests run OFFLINE.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_budget_estimator.py -v
"""

from __future__ import annotations

import json

import pytest

from model_harness.evals import budget
from model_harness.evals.report import save_eval_report


@pytest.fixture()
def store_dir(tmp_path, monkeypatch):
    d = tmp_path / "budget"
    monkeypatch.setenv("BUDGET_ESTIMATES_DIR", str(d))
    return d


# ──────────────────────────────────────────────────────────────
# Cold start
# ──────────────────────────────────────────────────────────────

class TestColdStart:
    def test_uncalibrated_with_safety_2(self, store_dir):
        est = budget.estimate_run("m1", "suite:x", 10)
        assert est["calibrated"] is False
        assert est["observations"] == 0
        assert est["safety_factor"] == 2.0
        # Conservative default seed: 20k tokens/task × 10 tasks × 2.0
        assert est["tokens"] == 20_000 * 10 * 2.0

    def test_seed_overrides(self, store_dir):
        est = budget.estimate_run(
            "m1", "suite:x", 4,
            seed_tokens_per_task=1000, seed_seconds_per_task=5,
        )
        assert est["tokens"] == 1000 * 4 * 2.0
        assert est["seconds"] == 5 * 4 * 2.0


# ──────────────────────────────────────────────────────────────
# EMA updates and convergence
# ──────────────────────────────────────────────────────────────

class TestEMA:
    def test_first_observation_seeds_emas(self, store_dir):
        budget.record_run("m1", "suite:x", 10, 100_000, 50, 500)
        est = budget.estimate_run("m1", "suite:x", 10)
        assert est["calibrated"] is True
        assert est["observations"] == 1
        # EMA seeded at 10k tokens/task; safety 1.5 - 0.04 = 1.46
        assert est["tokens"] == pytest.approx(10_000 * 10 * 1.46)
        assert est["seconds"] == pytest.approx(50 * 10 * 1.46)

    def test_ema_alpha(self, store_dir):
        budget.record_run("m1", "suite:x", 1, 1000, 10, 100)
        budget.record_run("m1", "suite:x", 1, 2000, 20, 200)
        entry = budget._load_store()["m1|suite:x"]
        # α = 0.3: 0.3*2000 + 0.7*1000
        assert entry["ema_tokens_per_task"] == pytest.approx(1300.0)
        assert entry["ema_steps_per_task"] == pytest.approx(13.0)
        assert entry["ema_seconds_per_task"] == pytest.approx(130.0)

    def test_convergence_over_stream(self, store_dir):
        # A constant observation stream converges onto the observed value.
        for _ in range(40):
            budget.record_run("m1", "suite:x", 5, 25_000, 25, 250)
        entry = budget._load_store()["m1|suite:x"]
        assert entry["ema_tokens_per_task"] == pytest.approx(5000.0, rel=1e-3)
        assert entry["ema_steps_per_task"] == pytest.approx(5.0, rel=1e-3)
        assert entry["ema_seconds_per_task"] == pytest.approx(50.0, rel=1e-3)
        assert entry["observations"] == 40

    def test_task_kinds_are_independent(self, store_dir):
        budget.record_run("m1", "suite:a", 1, 1000, 10, 100)
        budget.record_run("m1", "suite:b", 1, 9000, 90, 900)
        a = budget._load_store()["m1|suite:a"]
        assert a["ema_tokens_per_task"] == 1000


# ──────────────────────────────────────────────────────────────
# Safety factor
# ──────────────────────────────────────────────────────────────

class TestSafetyFactor:
    def test_decay_schedule(self, store_dir):
        assert budget._safety_factor(0) == 2.0
        # obs < 10: floor at 1.3 even though the raw decay dips lower
        assert budget._safety_factor(1) == pytest.approx(1.46)
        assert budget._safety_factor(5) == pytest.approx(1.3)  # raw: 1.3
        assert budget._safety_factor(9) == pytest.approx(1.3)  # raw: 1.14 → floored
        # obs >= 10: decay below 1.3 allowed again
        assert budget._safety_factor(10) == pytest.approx(1.1)  # raw: 1.1
        assert budget._safety_factor(100) == pytest.approx(1.1)  # floor 1.1

    def test_never_below_floor_with_many_observations(self, store_dir):
        for _ in range(50):
            budget.record_run("m1", "suite:x", 1, 1000, 10, 100)
        est = budget.estimate_run("m1", "suite:x", 1)
        assert est["safety_factor"] == pytest.approx(1.1)


# ──────────────────────────────────────────────────────────────
# Calibration
# ──────────────────────────────────────────────────────────────

class TestCalibration:
    def test_ratios_recorded_and_windowed(self, store_dir):
        for i in range(25):
            budget.record_run(
                "m1", "suite:x", 1, 1000, 10, 100, estimated_tokens=1500,
            )
        entry = budget._load_store()["m1|suite:x"]
        # Last 20 kept; ratio = estimate / actual = 1.5
        assert len(entry["calibration_ratios"]) == 20
        assert all(r == pytest.approx(1.5) for r in entry["calibration_ratios"])

    def test_calibration_report_math(self, store_dir):
        budget.record_run("m1", "suite:x", 1, 1000, 10, 100,
                          estimated_tokens=1200)
        budget.record_run("m1", "suite:x", 1, 1000, 10, 100,
                          estimated_tokens=800)
        report = budget.calibration_report("m1")
        entry = report["entries"]["m1|suite:x"]
        assert entry["runs"] == 2
        assert entry["mean_ratio"] == pytest.approx(1.0)  # (1.2 + 0.8) / 2
        assert report["mean_ratio"] == pytest.approx(1.0)

    def test_calibration_report_filters_model(self, store_dir):
        budget.record_run("m1", "suite:x", 1, 1000, 10, 100,
                          estimated_tokens=2000)
        budget.record_run("m2", "suite:x", 1, 1000, 10, 100,
                          estimated_tokens=1000)
        report = budget.calibration_report("m1")
        assert list(report["entries"]) == ["m1|suite:x"]
        assert report["mean_ratio"] == pytest.approx(2.0)

    def test_empty_report(self, store_dir):
        report = budget.calibration_report()
        assert report["entries"] == {}
        assert report["mean_ratio"] is None

    def test_no_ratio_without_estimate(self, store_dir):
        budget.record_run("m1", "suite:x", 1, 1000, 10, 100)
        entry = budget._load_store()["m1|suite:x"]
        assert entry["calibration_ratios"] == []


# ──────────────────────────────────────────────────────────────
# Persistence + cost
# ──────────────────────────────────────────────────────────────

class TestPersistence:
    def test_round_trip(self, store_dir):
        budget.record_run("m1", "suite:x", 4, 8000, 40, 400)
        path = store_dir / "budget_estimates.json"
        assert path.exists()
        raw = json.loads(path.read_text(encoding="utf-8"))
        entry = raw["m1|suite:x"]
        assert entry["observations"] == 1
        assert entry["ema_tokens_per_task"] == 2000
        assert entry["last_run"]["n_tasks"] == 4
        assert entry["last_run"]["total_steps"] == 40
        # Estimate reflects the persisted state.
        est = budget.estimate_run("m1", "suite:x", 4)
        assert est["calibrated"] is True

    def test_corrupt_store_treated_as_empty(self, store_dir):
        store_dir.mkdir(parents=True)
        (store_dir / "budget_estimates.json").write_text("{broken")
        est = budget.estimate_run("m1", "suite:x", 1)
        assert est["calibrated"] is False

    def test_cost_from_config_rates(self, store_dir):
        # deepseek-v4-flash rates come from core.config (peak card) — the
        # test derives the expectation from the same source so provider
        # repricings only change core/config.py, never this assertion.
        from model_harness.core.config import DEEPSEEK_V4_FLASH
        budget.record_run("deepseek-v4-flash", "suite:x", 1, 1000, 10, 100)
        est = budget.estimate_run("deepseek-v4-flash", "suite:x", 1)
        expected = (est["tokens"] / 1000
                    * (DEEPSEEK_V4_FLASH.cost_per_1k_input
                       + DEEPSEEK_V4_FLASH.cost_per_1k_output) / 2)
        assert est["cost_usd"] == pytest.approx(expected)

    def test_cost_explicit_rates(self, store_dir):
        est = budget.estimate_run(
            "m1", "suite:x", 1,
            seed_tokens_per_task=1000,
            cost_per_1k_input=0.01, cost_per_1k_output=0.03,
        )
        assert est["cost_usd"] == pytest.approx(est["tokens"] / 1000 * 0.02)


# ──────────────────────────────────────────────────────────────
# Eval report persistence
# ──────────────────────────────────────────────────────────────

class TestEvalReportPersistence:
    def test_save_writes_valid_json(self, tmp_path):
        report = {"suite_name": "x", "total_tasks": 2, "passed_tasks": 1}
        path = save_eval_report(report, "m1", tmp_path)
        assert path.parent == tmp_path / "eval_runs"
        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert loaded == report

    def test_filename_shape_without_profile(self, tmp_path):
        path = save_eval_report({}, "deepseek-v4-flash", tmp_path)
        name = path.name
        assert name.endswith("_deepseek-v4-flash.json")
        assert "profilev" not in name

    def test_filename_shape_with_profile_version(self, tmp_path):
        path = save_eval_report({}, "m1", tmp_path, profile_version=7)
        assert path.name.endswith("_m1_profilev7.json")
