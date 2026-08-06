"""
Offline tests for Usage/Stats of project roots (outside the workspaces root).

Regression: with a Kucatoo-Sites project active (e.g. Kucatoo-Code itself),
the Usage tab sent the absolute project path and got "usage unavailable:
Unknown workspace." — _resolve_under_root() only understood paths under the
workspaces root, and record_workspace_stats() silently dropped every record
whose root was a project. Both sides now resolve projects to a
``project:<name>`` stats key.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_workspaces
from model_harness.web.routes import register_routes


@pytest.fixture
def proj_env(monkeypatch, tmp_path):
    """Workspaces root + a registered project outside it; DATA_DIR isolated."""
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir()
    proj = tmp_path / "kucatoo-code-dev"
    proj.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(ws_root))
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps([
        {"name": "Kucatoo-Code", "path": str(proj)},
    ]), encoding="utf-8")
    monkeypatch.setenv("KUCATOO_PROJECTS_JSON", str(registry))

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    ported_common.set_workspace_root(proj)  # the project is active
    yield {"ws_root": ws_root, "proj": proj, "data_dir": data_dir}
    routes_workspaces._DATA_DIR = prev_data_dir
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def client(proj_env):
    app = Flask("test_usage_projects")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": proj_env["data_dir"],
        "prompts_dir": proj_env["data_dir"] / "prompts",
        "responses_dir": proj_env["data_dir"] / "responses",
        "log_dir": proj_env["data_dir"] / "logs",
    }
    register_routes(app)
    return app.test_client()


class TestProjectUsage:
    def test_record_and_read_back_by_abs_path(self, client, proj_env):
        routes_workspaces.record_workspace_stats({
            "ts": "2026-08-06T15:00:00", "model": "m1", "mode": "direct",
            "tokens": {"prompt": 10, "completion": 5, "total": 15},
            "cost_usd": 0.001, "elapsed_s": 1.0,
        })
        resp = client.get("/api/workspaces/usage?workspace=" +
                          str(proj_env["proj"]))
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["workspace"] == "project:Kucatoo-Code"
        assert data["total"] == 1
        assert data["aggregate"]["tokens"]["total"] == 15

    def test_stats_endpoint_accepts_project(self, client, proj_env):
        resp = client.get("/api/workspaces/stats?workspace=" +
                          str(proj_env["proj"]))
        assert resp.status_code == 200
        assert resp.get_json()["workspace"] == "project:Kucatoo-Code"

    def test_unknown_abs_path_still_rejected(self, client, tmp_path):
        resp = client.get("/api/workspaces/usage?workspace=" +
                          str(tmp_path / "nowhere"))
        assert resp.status_code == 400
        assert "Unknown workspace" in resp.get_json()["error"]

    def test_workspace_rel_names_unaffected(self, client, proj_env):
        (proj_env["ws_root"] / "alpha").mkdir()
        resp = client.get("/api/workspaces/stats?workspace=alpha")
        assert resp.status_code == 200
        assert resp.get_json()["workspace"] == "alpha"
