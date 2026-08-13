"""
Per-job-run cost tracking — workflow/job_runs.py + GET /api/job-runs.

Offline: a real WorkflowExecutor with a fake agent framework whose run
results carry token_usage-bearing steps; the API tests craft JSONL
records directly against a tmp DATA_DIR. Periods are rolling windows
ending now (day=24h, week=7d, month=30d, year=365d).
"""

from __future__ import annotations

import asyncio
import json
import types
from datetime import datetime, timedelta

import pytest
from flask import Flask

from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes
from model_harness.workflow import job_runs
from model_harness.workflow.dtos import (
    Schedule,
    TriggerType,
    WFStep,
    WFStepType,
    WorkflowDefinition5,
)
from model_harness.workflow.executor import WorkflowExecutor
from model_harness.workflow.scheduler import WorkflowSchedulerEngine


def _tok_step(prompt, completion):
    """Agent step carrying a token_usage dict (the real AgentStep shape)."""
    return types.SimpleNamespace(
        token_usage={
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        }
    )


def _agent_result(output="done", steps=None, model_used="kimi-for-coding"):
    return types.SimpleNamespace(
        output=output, steps=steps or [], model_used=model_used)


class _FakeAgentFramework:
    def __init__(self, result):
        self.result = result

    def create_agent(self, agent_type=None, model_id=None, **kw):
        return types.SimpleNamespace(agent_type=agent_type, model_id=model_id)

    async def run_agent(self, agent, goal):
        return self.result


def _workflow():
    return WorkflowDefinition5(id="wf", name="wf", steps=[
        WFStep(id="a1", type=WFStepType.AGENT, goal_template="do it")])


class TestAgentStepTokenCapture:
    def test_step_result_carries_tokens_and_model(self):
        executor = WorkflowExecutor(agent_framework=_FakeAgentFramework(
            _agent_result(steps=[_tok_step(1000, 500), _tok_step(200, 100)])))
        ctx = asyncio.run(executor.execute(
            _workflow(), initial_vars={"model_id": "kimi-for-coding"}))
        res = ctx.step_results["a1"]
        assert res["tokens"] == {
            "prompt": 1200, "completion": 600, "total": 1800}
        assert res["model_used"] == "kimi-for-coding"

    def test_step_result_tokens_none_without_usage(self):
        executor = WorkflowExecutor(agent_framework=_FakeAgentFramework(
            _agent_result(steps=[types.SimpleNamespace(token_usage={})])))
        ctx = asyncio.run(executor.execute(_workflow()))
        assert ctx.step_results["a1"]["tokens"] is None


class TestRecording:
    def test_scheduled_run_appends_record(self, tmp_path):
        executor = WorkflowExecutor(agent_framework=_FakeAgentFramework(
            _agent_result(steps=[_tok_step(1000, 500)])))
        engine = WorkflowSchedulerEngine(
            executor=executor,
            storage_path=str(tmp_path / "data" / "schedules"))
        engine.register_workflow(_workflow())
        schedule = Schedule(
            id="s1", workflow_id="wf", trigger_type=TriggerType.INTERVAL,
            interval_seconds=3600)
        engine.add_schedule(schedule)

        asyncio.run(engine._trigger_workflow(schedule))

        runs = job_runs.load_job_runs(tmp_path / "data")
        assert len(runs) == 1
        rec = runs[0]
        assert rec["schedule_id"] == "s1"
        assert rec["workflow_id"] == "wf"
        assert rec["triggered_by"] == "schedule:s1"
        assert rec["status"] == "completed"
        assert rec["duration_s"] >= 0
        assert rec["model_id"] == "kimi-for-coding"
        assert rec["tokens"] == {
            "prompt": 1000, "completion": 500, "total": 1500}
        # kimi-for-coding ProviderConfig rates: $0.001 in / $0.002 out /1k.
        assert rec["cost_usd"] == pytest.approx(
            1000 / 1000 * 0.001 + 500 / 1000 * 0.002)

    def test_null_cost_when_tokens_unknown(self, tmp_path):
        ctx = types.SimpleNamespace(
            execution_id="exec_x",
            workflow_id="wf",
            status=types.SimpleNamespace(value="completed"),
            started_at=datetime(2026, 8, 12, 10, 0, 0),
            completed_at=datetime(2026, 8, 12, 10, 1, 0),
            triggered_by="manual:s1",
            variables={"model_id": "kimi-for-coding"},
            step_results={"a1": {
                "output": "x", "agent_steps": 1,
                "tokens": None, "model_used": "kimi-for-coding"}},
        )
        rec = job_runs.record_job_run(
            ctx, schedule_id=None, data_dir=str(tmp_path), workspace="")
        assert rec["tokens"] is None
        assert rec["cost_usd"] is None
        assert rec["schedule_id"] is None
        assert rec["duration_s"] == 60.0
        assert rec["model_id"] == "kimi-for-coding"
        assert "workspace" not in rec

    def test_recording_is_fail_open(self, tmp_path):
        # data_dir points at an existing FILE: the mkdir/append must fail,
        # and record_job_run must swallow it (never fail a run).
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        ctx = types.SimpleNamespace(
            execution_id="e", workflow_id="wf", status="completed",
            started_at=None, completed_at=None, triggered_by="manual",
            variables={}, step_results={})
        assert job_runs.record_job_run(ctx, data_dir=str(blocker)) is None


class TestLoad:
    def test_corrupt_lines_skipped_newest_first(self, tmp_path):
        path = job_runs.job_runs_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        good_old = {"ts": "2026-08-11T10:00:00", "execution_id": "e2"}
        good_new = {"ts": "2026-08-12T10:00:00", "execution_id": "e1"}
        path.write_text(
            json.dumps(good_new) + "\n"
            + "not-json{\n\n"
            + json.dumps(good_old) + "\n"
            + '["a", "list"]\n',
            encoding="utf-8")
        runs = job_runs.load_job_runs(tmp_path)
        assert [r["execution_id"] for r in runs] == ["e1", "e2"]

    def test_missing_log_reads_empty(self, tmp_path):
        assert job_runs.load_job_runs(tmp_path / "missing") == []


def _write_records(data_dir, records):
    path = job_runs.job_runs_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _rec(hours_old, n):
    ts = (datetime.now() - timedelta(hours=hours_old)).isoformat(
        timespec="seconds")
    return {
        "ts": ts,
        "execution_id": f"e{n}",
        "workflow_id": "wf",
        "schedule_id": "s1",
        "triggered_by": "schedule:s1",
        "status": "completed",
        "duration_s": 12.5,
        "model_id": "kimi-for-coding",
        "tokens": {"prompt": 60, "completion": 40, "total": 100},
        "cost_usd": 0.01,
    }


class _FakeHarness:
    def __init__(self, scheduler):
        self.workflow_scheduler = scheduler


@pytest.fixture
def env(monkeypatch, tmp_path):
    scheduler = WorkflowSchedulerEngine(
        executor=types.SimpleNamespace(),
        storage_path=str(tmp_path / "data" / "schedules"))
    harness = _FakeHarness(scheduler)
    monkeypatch.setattr(routes_scheduler, "get_harness", lambda: harness)
    app = Flask("test_job_runs")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return {"client": app.test_client(), "data_dir": tmp_path / "data"}


class TestJobRunsApi:
    def test_empty_log(self, env):
        data = env["client"].get("/api/job-runs").get_json()
        assert data["ok"] is True
        assert data["runs"] == [] and data["total"] == 0
        assert data["page"] == 1 and data["page_size"] == 25
        assert data["subtotals"]["all"] == {
            "runs": 0, "tokens": 0, "cost_usd": 0.0}

    def test_pagination_newest_first(self, env):
        # 5 records: 1h, 2d, 10d, 40d, 400h old... ages chosen away from
        # every window edge (24h / 7d / 30d / 365d).
        ages_h = [1, 48, 240, 960, 9600]
        _write_records(env["data_dir"],
                       [_rec(h, i) for i, h in enumerate(ages_h)])

        data = env["client"].get(
            "/api/job-runs?page=1&page_size=2").get_json()
        assert data["total"] == 5
        assert data["page_size"] == 2
        assert [r["execution_id"] for r in data["runs"]] == ["e0", "e1"]

        data = env["client"].get(
            "/api/job-runs?page=3&page_size=2").get_json()
        assert [r["execution_id"] for r in data["runs"]] == ["e4"]

    def test_period_filter_and_subtotals(self, env):
        ages_h = [1, 48, 240, 960, 9600]  # h, 2d, 10d, 40d, 400d
        _write_records(env["data_dir"],
                       [_rec(h, i) for i, h in enumerate(ages_h)])

        data = env["client"].get("/api/job-runs?period=day").get_json()
        assert data["total"] == 1
        assert data["runs"][0]["execution_id"] == "e0"

        subs = data["subtotals"]
        # Rolling windows ending now: day=24h, week=7d, month=30d,
        # year=365d. Each record: 100 tokens, $0.01.
        assert subs["day"] == {"runs": 1, "tokens": 100, "cost_usd": 0.01}
        assert subs["week"] == {"runs": 2, "tokens": 200, "cost_usd": 0.02}
        assert subs["month"] == {"runs": 3, "tokens": 300, "cost_usd": 0.03}
        assert subs["year"] == {"runs": 4, "tokens": 400, "cost_usd": 0.04}
        assert subs["all"] == {"runs": 5, "tokens": 500, "cost_usd": 0.05}

    def test_subtotals_ignore_period_filter(self, env):
        _write_records(env["data_dir"], [_rec(1, 0), _rec(9600, 1)])
        data = env["client"].get("/api/job-runs?period=day").get_json()
        assert data["total"] == 1
        assert data["subtotals"]["all"]["runs"] == 2

    def test_corrupt_log_still_serves(self, env):
        path = job_runs.job_runs_path(env["data_dir"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(_rec(1, 0)) + "\nCORRUPT\n", encoding="utf-8")
        data = env["client"].get("/api/job-runs").get_json()
        assert data["ok"] is True and data["total"] == 1


class TestManualRunRecording:
    def test_manual_route_appends_record(self, env):
        engine = routes_scheduler.get_harness().workflow_scheduler
        ctx = types.SimpleNamespace(
            execution_id="exec_m",
            workflow_id="wf",
            status=types.SimpleNamespace(value="completed"),
            started_at=datetime(2026, 8, 12, 10, 0, 0),
            completed_at=datetime(2026, 8, 12, 10, 0, 30),
            triggered_by="manual:s1",
            variables={"model_id": "kimi-for-coding"},
            step_results={"a1": {
                "output": "x", "agent_steps": 1,
                "tokens": {"prompt": 60, "completion": 40, "total": 100},
                "model_used": "kimi-for-coding"}},
        )

        class _Exec:
            async def execute(self, workflow, initial_vars=None,
                              triggered_by="manual"):
                return ctx

        engine.executor = _Exec()
        engine.register_workflow(WorkflowDefinition5(
            id="wf", name="wf", steps=[]))
        engine.add_schedule(Schedule(
            id="s1", workflow_id="wf", trigger_type=TriggerType.INTERVAL,
            interval_seconds=3600))

        resp = env["client"].post("/api/schedules/s1/run")
        assert resp.get_json()["ok"] is True

        runs = job_runs.load_job_runs(env["data_dir"])
        assert len(runs) == 1
        rec = runs[0]
        assert rec["schedule_id"] == "s1"
        assert rec["status"] == "completed"
        assert rec["tokens"]["total"] == 100
        assert rec["cost_usd"] == pytest.approx(
            60 / 1000 * 0.001 + 40 / 1000 * 0.002)


class TestRecordEvalArms:
    def test_appends_subject_cost_record(self, tmp_path):
        comparison = {
            "baseline": {"total_tokens": 1000},
            "candidate": {"total_tokens": 2000},
        }
        rec = job_runs.record_eval_arms(
            "20260813_003058", "deepseek-v4-flash", comparison,
            schedule_id="profile-optimize-manual", data_dir=tmp_path)
        assert rec["workflow_id"] == "profile-optimize:eval"
        assert rec["model_id"] == "deepseek-v4-flash"
        assert rec["tokens"]["total"] == 3000
        assert rec["cost_usd"] is not None
        runs = job_runs.load_job_runs(tmp_path)
        assert len(runs) == 1
        assert runs[0]["triggered_by"] == "auto-evaluate"

    def test_skips_when_no_tokens(self, tmp_path):
        assert job_runs.record_eval_arms(
            "s", "m", {"skipped": "budget"}, data_dir=tmp_path) is None
        assert job_runs.load_job_runs(tmp_path) == []

    def test_never_raises_on_unwritable_dir(self):
        rec = job_runs.record_eval_arms(
            "s", "m", {"baseline": {"total_tokens": 5},
                       "candidate": {"total_tokens": 5}},
            data_dir=__import__('pathlib').Path('nul/impossible'))
        assert rec is None


class TestExecutionsHistoryMerge:
    def test_historical_records_appear_in_executions(self, env, monkeypatch):
        # Executor memory is empty (fresh process); the log holds runs
        # from before the "restart" — they must still list, with stamp.
        from model_harness.web import routes_workflows
        rec = {
            "ts": "2026-08-12T20:30:58",
            "execution_id": "exec_hist1",
            "workflow_id": "profile-optimize",
            "schedule_id": "profile-optimize-manual",
            "triggered_by": "manual:profile-optimize-manual",
            "status": "completed",
            "duration_s": 287.4,
            "model_id": "k3-256k",
            "tokens": {"prompt": 1, "completion": 1, "total": 2},
            "cost_usd": 0.001,
            "stamp": "20260813_004912",
            "subject_model_id": "qwen3.8-max",
        }
        path = env["data_dir"] / "job_runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        monkeypatch.setenv("DATA_DIR", str(env["data_dir"]))
        monkeypatch.setattr(
            routes_workflows, "get_harness",
            lambda: types.SimpleNamespace(
                workflow_scheduler=types.SimpleNamespace(
                    executor=types.SimpleNamespace(
                        list_executions=lambda: [],
                        get_execution=lambda eid: None))))
        data = env["client"].get("/api/workflows/executions").get_json()
        rows = {e["execution_id"]: e for e in data["executions"]}
        assert "exec_hist1" in rows
        row = rows["exec_hist1"]
        assert row["historical"] is True
        assert row["stamp"] == "20260813_004912"
        assert row["completed_at"] is not None  # derived from duration

    def test_live_executions_not_duplicated(self, env, monkeypatch):
        from model_harness.web import routes_workflows
        ctx = types.SimpleNamespace(
            status=types.SimpleNamespace(value="completed"),
            workflow_id="profile-optimize", started_at=None,
            completed_at=None, variables={"stamp": "s1"})
        executor = types.SimpleNamespace(
            list_executions=lambda: ["exec_live"],
            get_execution=lambda eid: ctx)
        monkeypatch.setattr(
            routes_workflows, "get_harness",
            lambda: types.SimpleNamespace(
                workflow_scheduler=types.SimpleNamespace(executor=executor)))
        rec = {"ts": "2026-08-12T20:30:58", "execution_id": "exec_live",
               "workflow_id": "profile-optimize", "status": "completed"}
        path = env["data_dir"] / "job_runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        monkeypatch.setenv("DATA_DIR", str(env["data_dir"]))
        data = env["client"].get("/api/workflows/executions").get_json()
        ids = [e["execution_id"] for e in data["executions"]]
        assert ids.count("exec_live") == 1
        row = [e for e in data["executions"]
               if e["execution_id"] == "exec_live"][0]
        assert row.get("stamp") == "s1"  # live row, not the log's
