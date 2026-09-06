"""
Offline tests for the workspace routes (``model_harness/web/routes_workspaces.py``).

Covers:
- ``GET /api/workspaces`` — listing workspaces under the WORKSPACE_DIR root.
- ``POST /api/workspaces/create`` — creation, duplicates, traversal rejection.
- ``POST /api/workspaces/activate`` — switching the active workspace,
  traversal rejection, persistence to ``<DATA_DIR>/active_workspace.json``.
- ``GET /api/workspaces/stats`` + ``record_workspace_stats`` — JSONL
  append-only stats store, aggregation (totals + per-model breakdown).

Everything runs against throwaway tmp_path dirs; WORKSPACE_DIR/DATA_DIR
env vars (the repo .env points them at D:/kucatoo-code) are overridden
per-test so nothing leaks into the real workspace.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_api_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_workspaces
from model_harness.web.routes import register_routes


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Isolated WORKSPACE_DIR/DATA_DIR + restored module state."""
    root = tmp_path / "workspaces"
    root.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(root))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    ported_common.set_workspace_root(root)
    yield {"root": root, "data_dir": data_dir}
    routes_workspaces._DATA_DIR = prev_data_dir
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    flask_app = Flask("test_workspaces")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": ws_env["data_dir"],
        "prompts_dir": ws_env["data_dir"] / "prompts",
        "responses_dir": ws_env["data_dir"] / "responses",
        "log_dir": ws_env["data_dir"] / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


# ──────────────────────────────────────────────────────────────────────
# List / create / activate
# ──────────────────────────────────────────────────────────────────────

class TestListWorkspaces:
    def test_list_includes_root(self, client, ws_env):
        resp = client.get("/api/workspaces")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        names = [w["name"] for w in data["workspaces"]]
        assert "." in names  # the root itself is selectable

    def test_list_shows_created_subdirs(self, client, ws_env):
        (ws_env["root"] / "alpha").mkdir()
        (ws_env["root"] / ".hidden").mkdir()  # dot-dirs are skipped
        data = client.get("/api/workspaces").get_json()
        names = [w["name"] for w in data["workspaces"]]
        assert "alpha" in names
        assert ".hidden" not in names

    def test_list_marks_active(self, client, ws_env):
        (ws_env["root"] / "beta").mkdir()
        client.post("/api/workspaces/activate", json={"path": "beta"})
        data = client.get("/api/workspaces").get_json()
        by_name = {w["name"]: w for w in data["workspaces"]}
        assert by_name["beta"]["active"] is True
        assert by_name["."]["active"] is False


class TestCreateWorkspace:
    def test_create_ok(self, client, ws_env):
        resp = client.post("/api/workspaces/create", json={"name": "proj"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["name"] == "proj"
        assert (ws_env["root"] / "proj").is_dir()

    def test_create_nested_ok(self, client, ws_env):
        resp = client.post(
            "/api/workspaces/create", json={"name": "group/sub"}
        )
        assert resp.status_code == 200
        assert (ws_env["root"] / "group" / "sub").is_dir()

    def test_create_missing_name_rejected(self, client):
        resp = client.post("/api/workspaces/create", json={})
        assert resp.status_code == 400

    def test_create_duplicate_rejected(self, client, ws_env):
        (ws_env["root"] / "dup").mkdir()
        resp = client.post("/api/workspaces/create", json={"name": "dup"})
        assert resp.status_code == 400

    def test_create_traversal_rejected(self, client, ws_env):
        for bad in ("../evil", "..", "a/../../evil", "/tmp/abs-evil"):
            resp = client.post("/api/workspaces/create", json={"name": bad})
            assert resp.status_code == 400, bad
        assert not (ws_env["root"].parent / "evil").exists()

    def test_create_dotfile_rejected(self, client):
        resp = client.post("/api/workspaces/create", json={"name": ".secret"})
        assert resp.status_code == 400


class TestActivateWorkspace:
    def test_activate_ok(self, client, ws_env):
        (ws_env["root"] / "alpha").mkdir()
        resp = client.post("/api/workspaces/activate", json={"path": "alpha"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["name"] == "alpha"
        assert ported_common.get_workspace_root() == (
            ws_env["root"] / "alpha"
        ).resolve()

    def test_activate_persists_to_disk(self, client, ws_env):
        (ws_env["root"] / "alpha").mkdir()
        client.post("/api/workspaces/activate", json={"path": "alpha"})
        active_file = ws_env["data_dir"] / "active_workspace.json"
        assert active_file.is_file()
        saved = json.loads(active_file.read_text(encoding="utf-8"))
        assert Path(saved["path"]).resolve() == (
            ws_env["root"] / "alpha"
        ).resolve()

    def test_activate_missing_path_rejected(self, client):
        resp = client.post("/api/workspaces/activate", json={})
        assert resp.status_code == 400

    def test_activate_nonexistent_rejected(self, client):
        resp = client.post(
            "/api/workspaces/activate", json={"path": "nope"}
        )
        assert resp.status_code == 400

    def test_activate_traversal_rejected(self, client, ws_env, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        for bad in ("../outside", "..", str(outside)):
            resp = client.post(
                "/api/workspaces/activate", json={"path": bad}
            )
            assert resp.status_code == 400, bad
        # Active workspace unchanged.
        assert ported_common.get_workspace_root() == ws_env["root"].resolve()

    def test_active_workspace_persistence_round_trip(self, client, ws_env):
        """Activate, then re-read the file as a restart would."""
        (ws_env["root"] / "round").mkdir()
        client.post("/api/workspaces/activate", json={"path": "round"})
        saved = json.loads(
            (ws_env["data_dir"] / "active_workspace.json").read_text(
                encoding="utf-8"
            )
        )
        # Simulate a restart: restore from the persisted file only.
        ported_common.set_workspace_root(None)
        restored = Path(saved["path"])
        assert restored.is_dir()
        ported_common.set_workspace_root(restored)
        assert ported_common.get_workspace_root() == restored.resolve()


# ──────────────────────────────────────────────────────────────────────
# Stats recording + aggregation
# ──────────────────────────────────────────────────────────────────────

class TestWorkspaceStats:
    def _record(self, ws_env, workspace, entries):
        """Record entries as if queries ran inside ``workspace``."""
        ported_common.set_workspace_root(ws_env["root"] / workspace)
        for entry in entries:
            routes_workspaces.record_workspace_stats(entry)
        ported_common.set_workspace_root(ws_env["root"])

    def test_record_writes_jsonl(self, ws_env):
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir()
        self._record(ws_env, "alpha", [
            {"model": "m1", "tokens": {"prompt": 10, "completion": 5,
                                       "cached": 0, "total": 15},
             "cost_usd": 0.001, "elapsed_s": 1.5, "ts": "2026-01-01T00:00:00"},
        ])
        stats_file = ws_env["data_dir"] / "workspace_stats" / "alpha.jsonl"
        assert stats_file.is_file()
        lines = stats_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0])["model"] == "m1"

    def test_stats_aggregation_totals_and_by_model(self, client, ws_env):
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir()
        self._record(ws_env, "alpha", [
            {"model": "m1", "tokens": {"prompt": 10, "completion": 5,
                                       "cached": 2, "total": 15},
             "cost_usd": 0.001, "elapsed_s": 1.0, "ts": "2026-01-01T00:00:00"},
            {"model": "m2", "tokens": {"prompt": 20, "completion": 10,
                                       "cached": 0, "total": 30},
             "cost_usd": 0.002, "elapsed_s": 2.0, "ts": "2026-01-02T00:00:00"},
            {"model": "m1", "tokens": {"prompt": 1, "completion": 1,
                                       "cached": 0, "total": 2},
             "cost_usd": 0.0005, "elapsed_s": 0.5, "ts": "2026-01-03T00:00:00"},
        ])
        resp = client.get("/api/workspaces/stats?workspace=alpha")
        assert resp.status_code == 200
        stats = resp.get_json()
        assert stats["ok"] is True
        assert stats["workspace"] == "alpha"
        assert stats["queries"] == 3
        assert stats["tokens"] == {
            "prompt": 31, "completion": 16, "cached": 2, "total": 47,
        }
        assert stats["cost_usd"] == pytest.approx(0.0035)
        assert stats["elapsed_s"] == pytest.approx(3.5)
        assert stats["first_activity"] == "2026-01-01T00:00:00"
        assert stats["last_activity"] == "2026-01-03T00:00:00"
        assert stats["by_model"]["m1"]["queries"] == 2
        assert stats["by_model"]["m1"]["tokens"]["total"] == 17
        assert stats["by_model"]["m2"]["queries"] == 1
        assert stats["by_model"]["m2"]["cost_usd"] == pytest.approx(0.002)

    def test_stats_empty_workspace(self, client, ws_env):
        (ws_env["root"] / "empty").mkdir()
        resp = client.get("/api/workspaces/stats?workspace=empty")
        assert resp.status_code == 200
        stats = resp.get_json()
        assert stats["queries"] == 0
        assert stats["tokens"]["total"] == 0
        assert stats["by_model"] == {}

    def test_stats_unknown_workspace_rejected(self, client):
        resp = client.get("/api/workspaces/stats?workspace=../evil")
        assert resp.status_code == 400

    def test_list_aggregates_stats(self, client, ws_env):
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir()
        self._record(ws_env, "alpha", [
            {"model": "m1", "tokens": {"prompt": 4, "completion": 2,
                                       "cached": 0, "total": 6},
             "cost_usd": 0.01, "elapsed_s": 1.0},
        ])
        data = client.get("/api/workspaces").get_json()
        by_name = {w["name"]: w for w in data["workspaces"]}
        assert by_name["alpha"]["stats"]["queries"] == 1
        assert by_name["alpha"]["stats"]["tokens"]["total"] == 6

    def test_record_skips_workspace_outside_root(self, ws_env, tmp_path):
        """Stats are fail-open: an out-of-root active workspace writes nothing."""
        ported_common.set_workspace_root(tmp_path)  # not under WORKSPACE_DIR
        routes_workspaces.record_workspace_stats({"model": "m1"})
        ported_common.set_workspace_root(ws_env["root"])
        stats_dir = ws_env["data_dir"] / "workspace_stats"
        assert not stats_dir.exists() or not any(stats_dir.iterdir())

    def test_record_with_new_fields_round_trip(self, ws_env):
        """Extended records (mode/provider/settings/prompt/response) persist."""
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir()
        self._record(ws_env, "alpha", [
            {"model": "m1", "mode": "direct", "provider": "kimi",
             "temperature": 0.6, "thinking": False,
             "reasoning_effort": "high",
             "prompt": "hello", "response": "world",
             "tokens": {"prompt": 3, "completion": 2, "cached": 0,
                        "total": 5},
             "cost_usd": 0.001, "elapsed_s": 1.0,
             "ts": "2026-01-01T00:00:00"},
        ])
        stats_file = ws_env["data_dir"] / "workspace_stats" / "alpha.jsonl"
        rec = json.loads(stats_file.read_text(encoding="utf-8").splitlines()[0])
        assert rec["mode"] == "direct"
        assert rec["provider"] == "kimi"
        assert rec["temperature"] == 0.6
        assert rec["thinking"] is False
        assert rec["reasoning_effort"] == "high"
        assert rec["prompt"] == "hello"
        assert rec["response"] == "world"

    def test_aggregate_tolerates_mixed_old_new_records(self, ws_env):
        """Old records (no mode/provider/…) and new ones aggregate together."""
        records = [
            # Old shape: no mode/provider/settings/prompt/response.
            {"model": "m1", "tokens": {"prompt": 10, "completion": 5,
                                       "cached": 0, "total": 15},
             "cost_usd": 0.001, "elapsed_s": 1.0,
             "ts": "2026-01-01T00:00:00"},
            # New shape.
            {"model": "m1", "mode": "agent", "provider": "kimi",
             "temperature": 1.0, "thinking": None, "reasoning_effort": None,
             "prompt": "p", "response": "r",
             "tokens": {"prompt": 20, "completion": 10, "cached": 4,
                        "total": 30},
             "cost_usd": 0.002, "elapsed_s": 2.0,
             "ts": "2026-01-02T00:00:00"},
        ]
        stats = routes_workspaces._aggregate_stats(records)
        assert stats["queries"] == 2
        assert stats["tokens"] == {
            "prompt": 30, "completion": 15, "cached": 4, "total": 45,
        }
        assert stats["cost_usd"] == pytest.approx(0.003)
        assert stats["by_model"]["m1"]["queries"] == 2


# ──────────────────────────────────────────────────────────────────────
# Usage endpoint (aggregate + paged raw records)
# ──────────────────────────────────────────────────────────────────────

class TestWorkspaceUsage:
    def _record(self, ws_env, workspace, entries):
        ported_common.set_workspace_root(ws_env["root"] / workspace)
        for entry in entries:
            routes_workspaces.record_workspace_stats(entry)
        ported_common.set_workspace_root(ws_env["root"])

    def _seed(self, ws_env, n=5):
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir(exist_ok=True)
        self._record(ws_env, "alpha", [
            {"model": "m1", "mode": "direct", "provider": "kimi",
             "temperature": 1.0, "thinking": True, "reasoning_effort": None,
             "prompt": f"prompt {i}", "response": f"response {i}",
             "tokens": {"prompt": 10, "completion": 5, "cached": 0,
                        "total": 15},
             "cost_usd": 0.001, "elapsed_s": 1.0,
             "ts": f"2026-01-0{i + 1}T00:00:00"}
            for i in range(n)
        ])

    def test_usage_shape(self, client, ws_env):
        self._seed(ws_env, n=2)
        resp = client.get("/api/workspaces/usage?workspace=alpha")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["workspace"] == "alpha"
        assert data["total"] == 2
        agg = data["aggregate"]
        assert agg["queries"] == 2
        assert agg["tokens"]["total"] == 30
        assert "by_model" in agg and "by_provider" in agg
        # Records newest-first, with the extended fields.
        assert [r["prompt"] for r in data["records"]] == [
            "prompt 1", "prompt 0",
        ]
        rec = data["records"][0]
        assert rec["mode"] == "direct"
        assert rec["provider"] == "kimi"
        assert rec["temperature"] == 1.0
        assert rec["thinking"] is True

    def test_usage_by_provider(self, client, ws_env):
        self._seed(ws_env, n=2)
        alpha = ws_env["root"] / "alpha"
        self._record(ws_env, "alpha", [
            {"model": "m2", "mode": "agent", "provider": "deepseek",
             "tokens": {"prompt": 4, "completion": 2, "cached": 0,
                        "total": 6},
             "cost_usd": 0.005, "elapsed_s": 3.0,
             "ts": "2026-02-01T00:00:00"},
        ])
        data = client.get("/api/workspaces/usage?workspace=alpha").get_json()
        by_provider = data["aggregate"]["by_provider"]
        assert by_provider["kimi"]["queries"] == 2
        assert by_provider["kimi"]["tokens"]["total"] == 30
        assert by_provider["deepseek"]["queries"] == 1
        assert by_provider["deepseek"]["cost_usd"] == pytest.approx(0.005)
        # Models nest under their own provider only (no cross-provider
        # duplication in the breakdown table).
        assert set(by_provider["kimi"]["by_model"]) == {"m1"}
        assert set(by_provider["deepseek"]["by_model"]) == {"m2"}
        assert by_provider["deepseek"]["by_model"]["m2"]["tokens"]["total"] == 6

    def test_usage_by_provider_falls_back_for_old_records(self, client, ws_env, monkeypatch):
        """Old records without a provider field resolve via the registry."""
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir()
        self._record(ws_env, "alpha", [
            {"model": "legacy-model",
             "tokens": {"prompt": 1, "completion": 1, "cached": 0,
                        "total": 2},
             "cost_usd": 0.0, "elapsed_s": 0.1,
             "ts": "2026-01-01T00:00:00"},
        ])
        routes_workspaces._PROVIDER_CACHE.clear()
        monkeypatch.setitem(
            routes_workspaces._PROVIDER_CACHE, "legacy-model", "kimi"
        )
        data = client.get("/api/workspaces/usage?workspace=alpha").get_json()
        assert data["aggregate"]["by_provider"]["kimi"]["queries"] == 1

    def test_usage_pagination(self, client, ws_env):
        self._seed(ws_env, n=5)
        page1 = client.get(
            "/api/workspaces/usage?workspace=alpha&limit=2&offset=0"
        ).get_json()
        page2 = client.get(
            "/api/workspaces/usage?workspace=alpha&limit=2&offset=2"
        ).get_json()
        assert page1["total"] == 5
        assert len(page1["records"]) == 2
        assert len(page2["records"]) == 2
        # Newest-first across pages, no overlap.
        prompts = [r["prompt"] for r in page1["records"] + page2["records"]]
        assert prompts == ["prompt 4", "prompt 3", "prompt 2", "prompt 1"]
        tail = client.get(
            "/api/workspaces/usage?workspace=alpha&limit=2&offset=4"
        ).get_json()
        assert [r["prompt"] for r in tail["records"]] == ["prompt 0"]

    def test_usage_unknown_workspace_rejected(self, client):
        resp = client.get("/api/workspaces/usage?workspace=../evil")
        assert resp.status_code == 400

    def test_usage_empty_workspace(self, client, ws_env):
        (ws_env["root"] / "empty").mkdir()
        data = client.get("/api/workspaces/usage?workspace=empty").get_json()
        assert data["ok"] is True
        assert data["total"] == 0
        assert data["records"] == []
        assert data["aggregate"]["queries"] == 0
        assert data["aggregate"]["by_provider"] == {}


class TestUsageExport:
    def _seed(self, ws_env):
        alpha = ws_env["root"] / "alpha"
        alpha.mkdir(exist_ok=True)
        ported_common.set_workspace_root(alpha)
        routes_workspaces.record_workspace_stats({
            "model": "m1", "mode": "direct", "provider": "kimi",
            "temperature": 1.0, "thinking": True, "reasoning_effort": None,
            "prompt": "tab\tand\nnewline", "response": "resp",
            "tokens": {"prompt": 10, "completion": 5, "cached": 0,
                       "total": 15},
            "cost_usd": 0.001, "elapsed_s": 1.0,
            "ts": "2026-01-01T00:00:00"})
        ported_common.set_workspace_root(ws_env["root"])

    def test_export_writes_tsv(self, client, ws_env, monkeypatch, tmp_path):
        # Redirect the export dir into the test sandbox (the route writes
        # under <BASE_DIR>/docs/costs).
        monkeypatch.setattr(routes_workspaces, "BASE_DIR", tmp_path)
        self._seed(ws_env)
        resp = client.get("/api/workspaces/usage/export?workspace=alpha")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["rows"] == 1
        path = tmp_path / "docs" / "costs" / data["filename"]
        assert data["filename"].startswith("usage-alpha-")
        assert path.exists()
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2  # header + one record
        header = lines[0].split("\t")
        assert header[:2] == ["ts", "workspace"]
        row = lines[1].split("\t")
        # One line per record, one cell per column: embedded tabs/newlines
        # in the prompt are sanitized away.
        assert len(row) == len(header)
        assert row[header.index("workspace")] == "alpha"
        assert row[header.index("total_tokens")] == "15"
        assert row[header.index("prompt")] == "tab and newline"

    def test_export_unknown_workspace_rejected(self, client):
        resp = client.get("/api/workspaces/usage/export?workspace=../evil")
        assert resp.status_code == 400

    def test_export_empty_workspace(self, client, ws_env, monkeypatch, tmp_path):
        monkeypatch.setattr(routes_workspaces, "BASE_DIR", tmp_path)
        (ws_env["root"] / "empty").mkdir()
        data = client.get(
            "/api/workspaces/usage/export?workspace=empty").get_json()
        assert data["ok"] is True
        assert data["rows"] == 0
        lines = (tmp_path / "docs" / "costs" / data["filename"]).read_text(
            encoding="utf-8").splitlines()
        assert len(lines) == 1  # header only


# ──────────────────────────────────────────────────────────────────────
# Tree endpoint (workspace picker)
# ──────────────────────────────────────────────────────────────────────

class TestWorkspaceTree:
    def _seed_dirs(self, root):
        (root / "alpha" / "src" / "app").mkdir(parents=True)
        (root / "alpha" / "node_modules" / "dep").mkdir(parents=True)
        (root / "beta").mkdir()
        (root / ".hidden").mkdir()

    def test_tree_shape_and_nesting(self, client, ws_env):
        self._seed_dirs(ws_env["root"])
        data = client.get("/api/workspaces/tree").get_json()
        assert data["ok"] is True
        tree = data["tree"]
        assert tree["name"] == "." and tree["label"] == "."
        names = {c["name"] for c in tree["children"]}
        assert names == {"alpha", "beta"}
        alpha = next(c for c in tree["children"] if c["name"] == "alpha")
        src = alpha["children"][0]
        assert src["name"] == "alpha/src"
        assert src["children"][0]["name"] == "alpha/src/app"

    def test_tree_skips_noise_and_hidden_dirs(self, client, ws_env):
        self._seed_dirs(ws_env["root"])
        data = client.get("/api/workspaces/tree").get_json()

        def names(node):
            found = {node["name"]}
            for c in node["children"]:
                found |= names(c)
            return found

        all_names = names(data["tree"])
        assert "alpha/node_modules" not in all_names
        assert ".hidden" not in all_names

    def test_tree_depth_limit(self, client, ws_env):
        self._seed_dirs(ws_env["root"])
        data = client.get("/api/workspaces/tree?depth=1").get_json()
        alpha = next(
            c for c in data["tree"]["children"] if c["name"] == "alpha"
        )
        assert alpha["children"] == []

    def test_tree_marks_active(self, client, ws_env):
        self._seed_dirs(ws_env["root"])
        ported_common.set_workspace_root(ws_env["root"] / "alpha" / "src")
        data = client.get("/api/workspaces/tree").get_json()
        alpha = next(
            c for c in data["tree"]["children"] if c["name"] == "alpha"
        )
        assert alpha["active"] is False
        assert alpha["children"][0]["active"] is True


# ──────────────────────────────────────────────────────────────────────
# Workspace-root sync between the two tool families
# ──────────────────────────────────────────────────────────────────────

def test_set_workspace_root_syncs_builtin(ws_env):
    """ported.common.set_workspace_root must also pin builtin.WORKSPACE_ROOT.

    Regression: workspace activation only moved the ported tools' boundary
    while builtin write_file kept resolving against the stale startup root.
    """
    from model_harness.tools import builtin

    prev = builtin.WORKSPACE_ROOT
    try:
        target = ws_env["root"] / "alpha"
        target.mkdir(exist_ok=True)
        ported_common.set_workspace_root(target)
        assert builtin.WORKSPACE_ROOT == target.resolve()
        # And builtin write_file resolution stays inside the new root.
        resolved = builtin._resolve_path("out.txt", "write_file")
        assert resolved == (target / "out.txt").resolve()
    finally:
        ported_common.set_workspace_root(None)
        builtin.WORKSPACE_ROOT = prev


# ──────────────────────────────────────────────────────────────────────
# Kucatoo-Sites project roots (projects.json)
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def projects_env(ws_env, monkeypatch, tmp_path):
    """A throwaway projects.json with one real and one missing project."""
    real = tmp_path / "project-a"
    real.mkdir()
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps([
        {"name": "Project A", "path": str(real),
         "category": "Tools", "description": "real project"},
        {"name": "Ghost", "path": str(tmp_path / "ghost"),
         "category": "", "description": ""},
    ]), encoding="utf-8")
    monkeypatch.setenv("KUCATOO_PROJECTS_JSON", str(registry))
    return {"real": real, "registry": registry}


class TestProjectsRoutes:
    def test_list_projects(self, client, projects_env, ws_env):
        resp = client.get("/api/projects")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["projects_file"] == str(projects_env["registry"])
        by_name = {p["name"]: p for p in data["projects"]}
        assert by_name["Project A"]["exists"] is True
        assert by_name["Project A"]["category"] == "Tools"
        # ws_env sets the active root to the workspaces root, not a project.
        assert by_name["Project A"]["active"] is False
        assert by_name["Ghost"]["exists"] is False

    def test_activate_project(self, client, projects_env, ws_env):
        resp = client.post("/api/projects/activate", json={
            "path": str(projects_env["real"]),
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["name"] == "Project A"
        assert ported_common.get_workspace_root() == \
            projects_env["real"].resolve()
        # Persisted like a workspace activation.
        persisted = json.loads(
            (ws_env["data_dir"] / "active_workspace.json").read_text(
                encoding="utf-8")
        )
        assert persisted["path"] == str(projects_env["real"].resolve())
        # And /api/projects now flags it active.
        data = client.get("/api/projects").get_json()
        by_name = {p["name"]: p for p in data["projects"]}
        assert by_name["Project A"]["active"] is True

    def test_activate_rejects_unregistered_path(self, client, projects_env):
        resp = client.post("/api/projects/activate", json={
            "path": "C:/Windows",
        })
        assert resp.status_code == 400
        assert "registered project" in resp.get_json()["error"]

    def test_activate_rejects_missing_dir(self, client, projects_env):
        resp = client.post("/api/projects/activate", json={
            "path": "ghost",
        })
        # "ghost" isn't the registered path string — resolve via the list.
        ghost = [p for p in client.get("/api/projects").get_json()["projects"]
                 if p["name"] == "Ghost"][0]
        resp = client.post("/api/projects/activate", json={
            "path": ghost["path"],
        })
        assert resp.status_code == 400
        assert "does not exist" in resp.get_json()["error"]

    def test_missing_registry_gives_empty_list(self, client, ws_env,
                                               monkeypatch, tmp_path):
        monkeypatch.setenv("KUCATOO_PROJECTS_JSON",
                           str(tmp_path / "nope.json"))
        # Native projects are a separate list under PROJECTS_ROOT — isolate
        # it too so a missing registry really means an empty projects list.
        monkeypatch.setenv("PROJECTS_ROOT", str(tmp_path / "projects"))
        resp = client.get("/api/projects")
        assert resp.status_code == 200
        assert resp.get_json()["projects"] == []


class TestFactoryProjectRoot:
    def test_persisted_project_root_honored(self, projects_env, ws_env,
                                            tmp_path):
        """A persisted active workspace OUTSIDE the workspaces root is
        honored when it's a registered project directory."""
        from model_harness.factory import _resolve_workspace_root

        base = tmp_path / "data2"
        base.mkdir()
        (base / "active_workspace.json").write_text(
            json.dumps({"path": str(projects_env["real"].resolve())}),
            encoding="utf-8",
        )
        assert _resolve_workspace_root(None, str(base)) == \
            projects_env["real"].resolve()

    def test_persisted_outside_root_rejected_when_not_project(
            self, projects_env, ws_env, tmp_path):
        """Outside-root paths that are NOT registered projects fall back."""
        from model_harness.factory import _resolve_workspace_root

        outsider = tmp_path / "outsider"
        outsider.mkdir()
        base = tmp_path / "data3"
        base.mkdir()
        (base / "active_workspace.json").write_text(
            json.dumps({"path": str(outsider)}), encoding="utf-8",
        )
        resolved = _resolve_workspace_root(None, str(base))
        assert resolved != outsider
        assert resolved == Path(
            os.environ["WORKSPACE_DIR"]).expanduser()
