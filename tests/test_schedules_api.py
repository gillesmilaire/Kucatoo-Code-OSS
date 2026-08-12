"""
Schedule management API — /api/schedules* + wiki history.

Uses a real WorkflowScheduler with a fake executor (offline); the
harness lookup is patched to a stub. The wiki-update job registration
(wiki_job.register_wiki_update_job) seeds the built-in workflow and the
default weekly schedule, exactly like factory startup.
"""

from __future__ import annotations

import json
import subprocess
import types
from datetime import datetime, timedelta

import pytest
from flask import Flask

from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes
from model_harness.workflow import wiki_job
from model_harness.workflow.scheduler import WorkflowSchedulerEngine
from model_harness.workflow.wiki_job import (
    DEFAULT_SCHEDULE_ID,
    WORKFLOW_ID,
    register_wiki_update_job,
)


class _FakeExecutor:
    def __init__(self):
        self.status_value = "completed"
        self.execution_id = "exec-fake"

    async def execute(self, workflow, initial_vars=None, triggered_by="manual"):
        self.last = (workflow.id, triggered_by)
        self.last_vars = dict(initial_vars or {})
        return types.SimpleNamespace(
            status=types.SimpleNamespace(value=self.status_value),
            execution_id=self.execution_id)


class _FakeHarness:
    def __init__(self, scheduler):
        self.workflow_scheduler = scheduler


@pytest.fixture
def env(monkeypatch, tmp_path):
    scheduler = WorkflowSchedulerEngine(
        executor=_FakeExecutor(), storage_path=str(tmp_path / "schedules"))
    register_wiki_update_job(scheduler)
    harness = _FakeHarness(scheduler)
    monkeypatch.setattr(routes_scheduler, "get_harness", lambda: harness)
    app = Flask("test_schedules_api")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return {"client": app.test_client(), "scheduler": scheduler}


class TestBuiltinRegistration:
    def test_workflow_and_default_schedule_registered(self, env):
        ws = env["scheduler"]
        assert WORKFLOW_ID in ws._workflows
        assert DEFAULT_SCHEDULE_ID in ws._schedules
        weekly = ws._schedules[DEFAULT_SCHEDULE_ID]
        assert weekly.interval_seconds == 7 * 24 * 3600
        assert weekly.enabled is True

    def test_registration_is_idempotent(self, env):
        ws = env["scheduler"]
        ws._schedules[DEFAULT_SCHEDULE_ID].enabled = False
        register_wiki_update_job(ws)  # user setting must survive
        assert ws._schedules[DEFAULT_SCHEDULE_ID].enabled is False

    def test_fresh_schedule_does_not_fire_on_first_tick(self, tmp_path):
        # A freshly seeded weekly schedule gets last_run=now, so the first
        # run is one full interval away — not the first tick after boot.
        ws = WorkflowSchedulerEngine(
            executor=_FakeExecutor(), storage_path=str(tmp_path / "schedules"))
        register_wiki_update_job(ws)
        weekly = ws._schedules[DEFAULT_SCHEDULE_ID]
        assert weekly.last_run is not None
        assert ws._should_run(weekly, datetime.now()) is False
        later = datetime.now() + timedelta(
            seconds=weekly.interval_seconds + 1)
        assert ws._should_run(weekly, later) is True

    def test_persisted_schedule_state_wins_over_seed(self, tmp_path):
        # A persisted (user-retimed/disabled) schedule on disk is loaded,
        # not clobbered by a fresh default seed.
        storage = tmp_path / "schedules"
        storage.mkdir()
        (storage / f"{DEFAULT_SCHEDULE_ID}.json").write_text(json.dumps({
            "id": DEFAULT_SCHEDULE_ID,
            "workflow_id": WORKFLOW_ID,
            "trigger_type": "interval",
            "interval_seconds": 86400,
            "enabled": False,
            "last_run": None,
        }), encoding="utf-8")
        ws = WorkflowSchedulerEngine(
            executor=_FakeExecutor(), storage_path=str(storage))
        register_wiki_update_job(ws)
        weekly = ws._schedules[DEFAULT_SCHEDULE_ID]
        assert weekly.enabled is False
        assert weekly.interval_seconds == 86400
        persisted = json.loads(
            (storage / f"{DEFAULT_SCHEDULE_ID}.json").read_text(
                encoding="utf-8"))
        assert persisted["enabled"] is False
        assert persisted["interval_seconds"] == 86400


class TestSchedulesApi:
    def test_list(self, env):
        data = env["client"].get("/api/schedules").get_json()
        ids = [s["id"] for s in data["schedules"]]
        assert DEFAULT_SCHEDULE_ID in ids

    def test_create_and_duplicate(self, env):
        resp = env["client"].post("/api/schedules", json={
            "workflow_id": WORKFLOW_ID, "interval_seconds": 86400})
        assert resp.status_code == 200
        assert resp.get_json()["schedule"]["interval_seconds"] == 86400
        resp = env["client"].post("/api/schedules", json={
            "workflow_id": WORKFLOW_ID, "interval_seconds": 86400})
        assert resp.status_code == 409

    def test_create_unknown_workflow_rejected(self, env):
        resp = env["client"].post("/api/schedules", json={
            "workflow_id": "nope", "interval_seconds": 3600})
        assert resp.status_code == 400

    def test_patch_enable_and_retime(self, env):
        resp = env["client"].patch(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}",
            json={"enabled": False, "interval_seconds": 86400})
        data = resp.get_json()
        assert data["ok"] is True
        assert data["schedule"]["enabled"] is False
        assert data["schedule"]["interval_seconds"] == 86400
        # Persisted: reloading from disk shows the same values
        # (the engine loads schedules in start(), not __init__).
        ws2 = WorkflowSchedulerEngine(
            executor=_FakeExecutor(),
            storage_path=str(env["scheduler"].storage_path))
        ws2._load_schedules()
        assert ws2._schedules[DEFAULT_SCHEDULE_ID].enabled is False

    def test_patch_unknown_404(self, env):
        resp = env["client"].patch("/api/schedules/nope", json={"enabled": False})
        assert resp.status_code == 404

    def test_delete(self, env):
        resp = env["client"].delete(f"/api/schedules/{DEFAULT_SCHEDULE_ID}")
        assert resp.get_json()["ok"] is True
        assert DEFAULT_SCHEDULE_ID not in env["scheduler"]._schedules
        assert not (env["scheduler"].storage_path
                    / f"{DEFAULT_SCHEDULE_ID}.json").exists()

    def test_run_now(self, env, monkeypatch):
        # Stub the diff writer so the test never touches the real repo.
        monkeypatch.setattr(
            wiki_job, "write_update_diff", lambda **kw: None)
        resp = env["client"].post(f"/api/schedules/{DEFAULT_SCHEDULE_ID}/run")
        data = resp.get_json()
        assert data["ok"] is True and data["status"] == "completed"
        assert env["scheduler"].executor.last == (
            WORKFLOW_ID, f"manual:{DEFAULT_SCHEDULE_ID}")

    def test_model_choice_persisted_and_injected(self, env, monkeypatch):
        # Stub the diff writer so the test never touches the real repo.
        monkeypatch.setattr(
            wiki_job, "write_update_diff", lambda **kw: None)
        # Choose a model for the job (persists on the schedule)…
        resp = env["client"].patch(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}",
            json={"model_id": "deepseek-v4-flash"})
        assert resp.get_json()["schedule"]["model_id"] == "deepseek-v4-flash"
        # …survives an engine reload from disk…
        ws2 = WorkflowSchedulerEngine(
            executor=_FakeExecutor(),
            storage_path=str(env["scheduler"].storage_path))
        ws2._load_schedules()
        assert ws2._schedules[DEFAULT_SCHEDULE_ID].model_id == \
            "deepseek-v4-flash"
        # …and reaches the run as a ctx variable for the agent step.
        env["client"].post(f"/api/schedules/{DEFAULT_SCHEDULE_ID}/run")
        assert env["scheduler"].executor.last_vars["model_id"] == \
            "deepseek-v4-flash"

    def test_workflow_definitions_listed(self, env):
        data = env["client"].get("/api/workflows/definitions").get_json()
        assert any(w["id"] == WORKFLOW_ID for w in data["workflows"])

    def test_list_exposes_initial_vars(self, env):
        data = env["client"].get("/api/schedules").get_json()
        s = next(x for x in data["schedules"] if x["id"] == DEFAULT_SCHEDULE_ID)
        assert s["initial_vars"] == {}

    def test_patch_initial_vars_merge_clear_and_persist(self, env):
        resp = env["client"].patch(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}",
            json={"initial_vars": {"subject_model_id": "glm-5.2",
                                   "auto_evaluate": "1"}})
        data = resp.get_json()
        assert data["ok"] is True
        assert data["schedule"]["initial_vars"] == {
            "subject_model_id": "glm-5.2", "auto_evaluate": "1"}
        # A second patch merges shallowly — the first keys survive.
        resp = env["client"].patch(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}",
            json={"initial_vars": {"eval_budget_usd": "2.50"}})
        vars_ = resp.get_json()["schedule"]["initial_vars"]
        assert vars_["subject_model_id"] == "glm-5.2"
        assert vars_["eval_budget_usd"] == "2.50"
        # Empty string / null clear a key; unrelated keys stay.
        resp = env["client"].patch(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}",
            json={"initial_vars": {"auto_evaluate": "",
                                   "eval_budget_usd": None}})
        vars_ = resp.get_json()["schedule"]["initial_vars"]
        assert vars_ == {"subject_model_id": "glm-5.2"}
        # Persisted: an engine reload from disk sees the same vars.
        ws2 = WorkflowSchedulerEngine(
            executor=_FakeExecutor(),
            storage_path=str(env["scheduler"].storage_path))
        ws2._load_schedules()
        assert ws2._schedules[DEFAULT_SCHEDULE_ID].initial_vars == \
            {"subject_model_id": "glm-5.2"}

    def test_patch_initial_vars_rejects_bad_shapes(self, env):
        url = f"/api/schedules/{DEFAULT_SCHEDULE_ID}"
        for bad in (["a"], "x", 3):
            resp = env["client"].patch(url, json={"initial_vars": bad})
            assert resp.status_code == 400
        # Non-scalar values are rejected…
        resp = env["client"].patch(
            url, json={"initial_vars": {"k": {"nested": 1}}})
        assert resp.status_code == 400
        # …oversized values are rejected…
        resp = env["client"].patch(
            url, json={"initial_vars": {"k": "v" * 201}})
        assert resp.status_code == 400
        # …too many keys are rejected…
        resp = env["client"].patch(
            url, json={"initial_vars": {f"k{i}": "v" for i in range(21)}})
        assert resp.status_code == 400
        # …and a rejected patch changes nothing.
        data = env["client"].get("/api/schedules").get_json()
        s = next(x for x in data["schedules"] if x["id"] == DEFAULT_SCHEDULE_ID)
        assert s["initial_vars"] == {}


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root)] + list(args),
        check=True, capture_output=True, text=True)


def _git_out(root, *args):
    return subprocess.run(
        ["git", "-C", str(root)] + list(args),
        check=True, capture_output=True, text=True).stdout.strip()


def _init_repo(root):
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")


class TestWriteUpdateDiff:
    def test_diff_file_has_real_committed_and_working_sections(
            self, tmp_path):
        from model_harness.workflow.wiki_job import write_update_diff
        _init_repo(tmp_path)
        wiki = tmp_path / "docs" / "wiki"
        wiki.mkdir(parents=True)
        (tmp_path / "code.py").write_text("v1\n", encoding="utf-8")
        (wiki / "tracked.md").write_text("# tracked\n", encoding="utf-8")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "c1")
        base = _git_out(tmp_path, "rev-parse", "HEAD")
        # Committed drift on a NON-wiki path (proves there is no
        # '-- docs/wiki' path filter anymore).
        (tmp_path / "code.py").write_text("v2\n", encoding="utf-8")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "c2")
        head = _git_out(tmp_path, "rev-parse", "HEAD")
        (wiki / ".wiki-state.json").write_text(
            json.dumps({"last_commit": base, "updated": "2026-01-01"}),
            encoding="utf-8")
        # Working-tree: one untracked code file, one untracked wiki page,
        # and one untracked history file (must be excluded).
        (tmp_path / "newmodule.py").write_text("new\n", encoding="utf-8")
        (wiki / "newpage.md").write_text("# new\n", encoding="utf-8")
        hist = wiki / "history"
        hist.mkdir()
        (hist / "20200101-000000-wiki-update.diff").write_text(
            "old\n", encoding="utf-8")

        path = write_update_diff(execution_id="exec-1234567890",
                                 _root=tmp_path)
        assert path is not None
        assert path.parent == hist
        text = path.read_text(encoding="utf-8")
        first_line = text.splitlines()[0]
        assert first_line.startswith("# wiki-update diff — ")
        assert first_line.endswith("(execution exec-1234567890)")
        assert (f"## Committed since last wiki refresh "
                f"({base[:7]}..HEAD)") in text
        assert "diff --git a/code.py b/code.py" in text
        assert "## Working-tree changes (uncommitted, incl. this run)" \
            in text
        assert "?? newmodule.py" in text
        assert "?? docs/wiki/newpage.md" in text
        # Self-referential clutter excluded from the untracked listing.
        assert "docs/wiki/history" not in text
        # The writer (not the agent) advanced .wiki-state.json to HEAD.
        state = json.loads(
            (wiki / ".wiki-state.json").read_text(encoding="utf-8"))
        assert state["last_commit"] == head
        assert state["updated"] == datetime.now().strftime("%Y-%m-%d")

    def test_no_file_when_both_sections_empty(self, tmp_path):
        from model_harness.workflow.wiki_job import write_update_diff
        _init_repo(tmp_path)
        (tmp_path / "code.py").write_text("v1\n", encoding="utf-8")
        # Ignore the wiki dir so the untracked state file / history
        # clutter stays out of git status (as a committed repo would).
        (tmp_path / ".gitignore").write_text("docs/wiki/\n",
                                             encoding="utf-8")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "c1")
        head = _git_out(tmp_path, "rev-parse", "HEAD")
        wiki = tmp_path / "docs" / "wiki"
        hist = wiki / "history"
        hist.mkdir(parents=True)
        (wiki / ".wiki-state.json").write_text(
            json.dumps({"last_commit": head, "updated": "2026-01-01"}),
            encoding="utf-8")
        old = hist / "20200101-000000-wiki-update.diff"
        old.write_text("old\n", encoding="utf-8")

        assert write_update_diff(execution_id="exec-empty",
                                 _root=tmp_path) is None
        # No new null-diff clutter; the pre-existing file is untouched.
        assert list(hist.glob("*.diff")) == [old]

    def test_not_a_git_repo_returns_none_fail_open(self, tmp_path):
        from model_harness.workflow.wiki_job import write_update_diff
        assert write_update_diff(execution_id="exec-nogit",
                                 _root=tmp_path) is None
        assert not (tmp_path / "docs").exists()


class TestDiffOnlyOnSuccess:
    def test_run_now_writes_diff_on_success(self, env, monkeypatch):
        calls = []
        monkeypatch.setattr(wiki_job, "write_update_diff",
                            lambda **kw: calls.append(kw))
        resp = env["client"].post(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}/run")
        assert resp.get_json()["ok"] is True
        assert calls == [{"execution_id": "exec-fake"}]

    def test_run_now_no_diff_on_failure(self, env, monkeypatch):
        env["scheduler"].executor.status_value = "failed"
        calls = []
        monkeypatch.setattr(wiki_job, "write_update_diff",
                            lambda **kw: calls.append(kw))
        resp = env["client"].post(
            f"/api/schedules/{DEFAULT_SCHEDULE_ID}/run")
        assert resp.get_json()["ok"] is False
        assert resp.get_json()["status"] == "failed"
        assert calls == []

    @pytest.mark.asyncio
    async def test_scheduled_run_writes_diff_on_success(
            self, tmp_path, monkeypatch):
        scheduler = WorkflowSchedulerEngine(
            executor=_FakeExecutor(),
            storage_path=str(tmp_path / "schedules"))
        register_wiki_update_job(scheduler)
        calls = []
        monkeypatch.setattr(wiki_job, "write_update_diff",
                            lambda **kw: calls.append(kw))
        await scheduler._trigger_workflow(
            scheduler._schedules[DEFAULT_SCHEDULE_ID])
        assert calls == [{"execution_id": "exec-fake"}]

    @pytest.mark.asyncio
    async def test_scheduled_run_no_diff_on_failure(
            self, tmp_path, monkeypatch):
        scheduler = WorkflowSchedulerEngine(
            executor=_FakeExecutor(),
            storage_path=str(tmp_path / "schedules"))
        register_wiki_update_job(scheduler)
        scheduler.executor.status_value = "failed"
        calls = []
        monkeypatch.setattr(wiki_job, "write_update_diff",
                            lambda **kw: calls.append(kw))
        await scheduler._trigger_workflow(
            scheduler._schedules[DEFAULT_SCHEDULE_ID])
        assert calls == []
