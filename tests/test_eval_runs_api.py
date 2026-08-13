"""
Eval-exam run API — /api/eval/suites, /api/eval/run, /api/eval/runs.

Fully offline: suites come from a crafted tmp dir, the model registry is
a stub harness, and the subprocess launch seam (routes_eval._launch) is
replaced with a fake Popen. The real run_evals.py is never executed.
"""

from __future__ import annotations

import json
import threading
import time
import types

import pytest
from flask import Flask

from model_harness.evals import budget
from model_harness.web import routes_eval
from model_harness.web.routes import register_routes

MODEL_ID = "fake-model"


class _FakeHarness:
    def __init__(self):
        self.registry = {
            MODEL_ID: types.SimpleNamespace(
                cost_per_1k_input=0.001, cost_per_1k_output=0.002),
        }


def _write_suite(suites_dir, name, tasks):
    (suites_dir / name).write_text(json.dumps({
        "name": name.replace(".json", "").replace("_", "-"),
        "version": "1.0",
        "tasks": tasks,
    }), encoding="utf-8")


@pytest.fixture
def env(monkeypatch, tmp_path):
    suites_dir = tmp_path / "suites"
    suites_dir.mkdir()
    _write_suite(suites_dir, "alpha_suite.json", [
        {"id": "t1", "query": "q", "max_steps": 4},
        {"id": "t2", "query": "q", "split": "visible", "max_tokens": 1000},
        {"id": "t3", "query": "q", "split": "heldout"},
    ])
    _write_suite(suites_dir, "beta_suite.json", [
        {"id": "b1", "query": "q", "split": "heldout"},
    ])
    monkeypatch.setattr(routes_eval, "_SUITES_DIR", suites_dir)
    monkeypatch.setattr(routes_eval, "get_harness", lambda: _FakeHarness())
    # Keep the budget store isolated/offline.
    monkeypatch.setenv("BUDGET_ESTIMATES_DIR", str(tmp_path / "budget"))
    routes_eval._RUNS.clear()

    app = Flask("test_eval_runs_api")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    yield {"client": app.test_client(), "data_dir": tmp_path / "data"}
    routes_eval._RUNS.clear()


class _FakeProc:
    """Minimal Popen stand-in: pid + wait()."""

    def __init__(self, exit_event, returncode, on_wait=None):
        self.pid = 4242
        self._exit_event = exit_event
        self._returncode = returncode
        self._on_wait = on_wait

    def wait(self):
        if self._on_wait:
            self._on_wait()
        self._exit_event.wait(timeout=10)
        return self._returncode


def _patch_launch(monkeypatch, data_dir, returncode=0, block=True,
                  report=None):
    """Replace routes_eval._launch with a fake that 'runs' instantly
    (or blocks until released) and optionally writes a report file."""
    exit_event = threading.Event()
    if not block:
        exit_event.set()
    captured = {}

    def on_wait():
        if report is not None:
            runs_dir = data_dir / "eval_runs"
            runs_dir.mkdir(parents=True, exist_ok=True)
            (runs_dir / f"20260813_120000_{MODEL_ID}.json").write_text(
                json.dumps(report), encoding="utf-8")

    def fake_launch(cmd, env, log_path, cwd):
        captured["cmd"] = cmd
        captured["env"] = env
        log_f = log_path.open("w", encoding="utf-8")
        log_f.write("fake runner output\n")
        log_f.flush()
        proc = _FakeProc(exit_event, returncode, on_wait=on_wait)
        return proc, log_f

    monkeypatch.setattr(routes_eval, "_launch", fake_launch)
    captured["release"] = exit_event.set
    return captured


def _wait_until_done(client, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        runs = client.get("/api/eval/runs").get_json()["runs"]
        if runs and all(r["status"] != "running" for r in runs):
            return runs
        time.sleep(0.02)
    raise AssertionError("run did not finish in time")


def _post(client, **overrides):
    body = {"model_id": MODEL_ID, "suite": "alpha_suite.json",
            "split": "all"}
    body.update(overrides)
    return client.post("/api/eval/run", json=body)


class TestSuitesListing:
    def test_counts_and_splits(self, env):
        data = env["client"].get("/api/eval/suites").get_json()
        assert data["ok"] is True
        suites = {s["name"]: s for s in data["suites"]}
        assert set(suites) == {"alpha_suite.json", "beta_suite.json"}
        alpha = suites["alpha_suite.json"]
        assert alpha["title"] == "alpha-suite"
        assert alpha["n_tasks"] == 3
        assert alpha["visible"] == 2  # t1 has no split marker -> visible
        assert alpha["heldout"] == 1
        assert alpha["splits"] == ["heldout", "visible"]
        beta = suites["beta_suite.json"]
        assert (beta["n_tasks"], beta["visible"], beta["heldout"]) == (1, 0, 1)


class TestRunValidation:
    def test_unknown_model_400(self, env):
        res = _post(env["client"], model_id="nope")
        assert res.status_code == 400
        assert "Unknown model" in res.get_json()["error"]

    def test_missing_model_400(self, env):
        res = env["client"].post("/api/eval/run",
                                 json={"suite": "alpha_suite.json"})
        assert res.status_code == 400

    def test_unknown_suite_400(self, env):
        res = _post(env["client"], suite="missing.json")
        assert res.status_code == 400
        assert "Unknown suite" in res.get_json()["error"]

    def test_bad_split_400(self, env):
        res = _post(env["client"], split="sideways")
        assert res.status_code == 400
        assert "split" in res.get_json()["error"]

    def test_bad_budget_400(self, env):
        res = _post(env["client"], budget_usd="lots")
        assert res.status_code == 400


class TestBudgetGate:
    def test_estimate_over_budget_409(self, env, monkeypatch):
        monkeypatch.setattr(budget, "estimate_run", lambda *a, **k: {
            "tokens": 1000, "cost_usd": 5.0, "seconds": 60,
            "safety_factor": 2.0, "observations": 0, "calibrated": False,
        })
        res = _post(env["client"], budget_usd=1.0)
        assert res.status_code == 409
        data = res.get_json()
        assert data["ok"] is False
        assert data["estimate"]["cost_usd"] == 5.0
        # Nothing was started.
        assert routes_eval._RUNS == []

    def test_under_budget_starts(self, env, monkeypatch):
        _patch_launch(monkeypatch, env["data_dir"], block=False)
        monkeypatch.setattr(budget, "estimate_run", lambda *a, **k: {
            "tokens": 1000, "cost_usd": 0.5, "seconds": 60,
            "safety_factor": 2.0, "observations": 0, "calibrated": False,
        })
        res = _post(env["client"], budget_usd=1.0)
        assert res.status_code == 200
        assert res.get_json()["ok"] is True
        _wait_until_done(env["client"])


class TestRunLifecycle:
    def test_done_run_attaches_report(self, env, monkeypatch):
        report = {"pass_rate": 0.75, "totals": {"tokens": 12345}}
        _patch_launch(monkeypatch, env["data_dir"], returncode=0,
                      block=False, report=report)
        res = _post(env["client"], split="visible", judge=True)
        assert res.status_code == 200
        run = res.get_json()["run"]
        assert run["status"] == "running"
        assert run["pid"] == 4242
        runs = _wait_until_done(env["client"])
        entry = runs[0]
        assert entry["status"] == "done"
        assert entry["returncode"] == 0
        assert entry["pass_rate"] == 0.75
        assert entry["total_tokens"] == 12345
        assert entry["report_path"].endswith(f"_{MODEL_ID}.json")
        assert entry["elapsed_s"] >= 0

    def test_launch_command_and_env(self, env, monkeypatch):
        captured = _patch_launch(monkeypatch, env["data_dir"], block=False)
        _post(env["client"], split="heldout", judge=True)
        cmd = captured["cmd"]
        assert cmd[1].endswith("run_evals.py")
        assert "--split" in cmd and "heldout" in cmd
        assert "--judge" in cmd and "--no-judge" not in cmd
        assert captured["env"]["EVAL_MODEL_ID"] == MODEL_ID
        _wait_until_done(env["client"])

    def test_no_judge_flag_default(self, env, monkeypatch):
        captured = _patch_launch(monkeypatch, env["data_dir"], block=False)
        _post(env["client"])
        assert "--no-judge" in captured["cmd"]
        _wait_until_done(env["client"])

    def test_failed_run_carries_log_tail(self, env, monkeypatch):
        _patch_launch(monkeypatch, env["data_dir"], returncode=2,
                      block=False)
        res = _post(env["client"])
        assert res.status_code == 200
        runs = _wait_until_done(env["client"])
        entry = runs[0]
        assert entry["status"] == "failed"
        assert entry["returncode"] == 2
        assert "fake runner output" in entry["error_tail"]

    def test_duplicate_run_409(self, env, monkeypatch):
        captured = _patch_launch(monkeypatch, env["data_dir"], block=True)
        res = _post(env["client"])
        assert res.status_code == 200
        res2 = _post(env["client"])
        assert res2.status_code == 409
        assert "already running" in res2.get_json()["error"]
        # A different suite for the same model is fine.
        res3 = _post(env["client"], suite="beta_suite.json")
        assert res3.status_code == 200
        captured["release"]()
        _wait_until_done(env["client"])


class TestRunsListing:
    def test_shape_and_order(self, env, monkeypatch):
        _patch_launch(monkeypatch, env["data_dir"], block=False)
        _post(env["client"])
        _post(env["client"], suite="beta_suite.json")
        runs = _wait_until_done(env["client"])
        assert len(runs) == 2
        # Newest first.
        assert runs[0]["suite"] == "beta_suite.json"
        assert runs[1]["suite"] == "alpha_suite.json"
        expected = {"run_id", "model", "suite", "split", "judge", "status",
                    "started_at", "ended_ts", "pid", "returncode",
                    "log_path", "report_path", "pass_rate", "total_tokens",
                    "elapsed_s"}
        assert expected <= set(runs[0])

    def test_report_refresh_from_disk(self, env, monkeypatch):
        """A done run with no parsed report picks it up on a later GET."""
        _patch_launch(monkeypatch, env["data_dir"], block=False)
        _post(env["client"])
        runs = _wait_until_done(env["client"])
        assert runs[0]["pass_rate"] is None
        # Report lands late; the next listing attaches it.
        runs_dir = env["data_dir"] / "eval_runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        (runs_dir / f"20260813_130000_{MODEL_ID}.json").write_text(json.dumps({
            "pass_rate": 1.0, "totals": {"tokens": 42},
        }), encoding="utf-8")
        runs = env["client"].get("/api/eval/runs").get_json()["runs"]
        assert runs[0]["pass_rate"] == 1.0
        assert runs[0]["total_tokens"] == 42

    def test_exit_one_with_report_counts_as_done(self, env, monkeypatch):
        # run_evals exits 1 when any task fails (CI-gate semantics) —
        # that is not a run failure when a report was produced.
        _patch_launch(monkeypatch, env["data_dir"], returncode=1,
                      block=False,
                      report={"pass_rate": 0.9,
                              "totals": {"tokens": 12345}})
        res = _post(env["client"])
        assert res.status_code == 200
        runs = _wait_until_done(env["client"])
        entry = runs[0]
        assert entry["status"] == "done"
        assert entry["returncode"] == 1
        assert entry["pass_rate"] == pytest.approx(0.9)
        assert entry["total_tokens"] == 12345
