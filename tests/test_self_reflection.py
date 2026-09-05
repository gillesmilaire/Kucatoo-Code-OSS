"""
Offline tests for the self-workspace moat (role-gated, 2026-09-03).

When the active workspace root is the app's own source tree (the registered
Kucatoo-Code project in projects.json):

- ``self_workspace_active()`` detects the self workspace.
- ``GET /api/projects`` flags the self entry so the UI can lock agent mode
  for non-operators.
- ``self_workspace_denied()`` is True for non-operators (the request gates
  refuse query/tools/instruct with 403) and False for the operator (full
  self-maintenance preserved). With no auth configured at all, every
  request resolves as owner — the local operator's machine is exempt.

Everything runs against throwaway tmp_path dirs.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web.routes_common import (
    BASE_DIR,
    self_workspace_active,
    self_workspace_denied,
)
from model_harness.web.routes import register_routes


@pytest.fixture
def root_guard():
    """Restore the pinned workspace root after each test."""
    prev = ported_common.WORKSPACE_ROOT
    yield
    ported_common.set_workspace_root(prev)


class TestSelfWorkspaceActive:
    def test_true_when_root_is_base_dir(self, root_guard):
        ported_common.set_workspace_root(BASE_DIR)
        assert self_workspace_active() is True

    def test_false_for_other_root(self, root_guard, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        assert self_workspace_active() is False

    def test_false_for_subdir_of_app(self, root_guard):
        # A subdirectory of the app tree is not the tree itself.
        ported_common.set_workspace_root(BASE_DIR / "model_harness")
        assert self_workspace_active() is False


class TestSelfWorkspaceDenied:
    def test_not_denied_when_workspace_elsewhere(self, root_guard, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        assert self_workspace_denied() is False

    def test_denied_for_anonymous_request_on_self_workspace(
            self, root_guard, monkeypatch, tmp_path):
        # Auth configured (token set) + no presented credential → role None
        # → non-operator → denied. Drive through a request context so
        # is_operator() can resolve the role.
        ported_common.set_workspace_root(BASE_DIR)
        monkeypatch.setenv("KUCATOO_API_TOKEN", "secret-token")
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        app = Flask("test_moat")
        app.secret_key = "test"
        app.config["KUCATOO_API_TOKEN"] = "secret-token"
        app.config["STORAGE_PATHS"] = {
            "data_dir": tmp_path / "data",
            "prompts_dir": tmp_path / "prompts",
            "responses_dir": tmp_path / "responses",
            "log_dir": tmp_path / "logs",
        }
        app.config["DATA_DIR_PATH"] = tmp_path / "data"
        from model_harness.web import auth as web_auth

        web_auth.init_auth(app)
        with app.test_client() as c:
            resp = c.get("/api/models")
            assert resp.status_code in (200, 401, 403)  # route itself is open
            with app.test_request_context("/api/query", method="POST"):
                from flask import g

                assert getattr(g, "user_role", None) in (None,)
                # is_operator False → denied True on the self workspace.
                assert self_workspace_denied() is True

    def test_denied_without_request_context_fails_closed(self, root_guard):
        ported_common.set_workspace_root(BASE_DIR)
        # No request context: is_operator() returns False → denied (fail-closed).
        assert self_workspace_denied() is True


@pytest.fixture
def self_env(monkeypatch, tmp_path, root_guard):
    """Registry with one self entry + one other; workspace pinned to BASE_DIR."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps([
        {"name": "Kucatoo-Code", "path": str(BASE_DIR)},
        {"name": "Other", "path": str(tmp_path / "other")},
    ]), encoding="utf-8")
    monkeypatch.setenv("KUCATOO_PROJECTS_JSON", str(registry))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "other").mkdir()
    ported_common.set_workspace_root(BASE_DIR)
    return tmp_path


@pytest.fixture
def client(self_env):
    app = Flask("test_self_reflection")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": self_env / "data",
        "prompts_dir": self_env / "prompts",
        "responses_dir": self_env / "responses",
        "log_dir": self_env / "logs",
    }
    register_routes(app)
    return app.test_client()


class TestProjectsSelfFlag:
    def test_self_entry_flagged(self, client):
        data = client.get("/api/projects").get_json()
        by_name = {p["name"]: p for p in data["projects"]}
        assert by_name["Kucatoo-Code"]["self"] is True
        assert by_name["Kucatoo-Code"]["active"] is True
        assert by_name["Other"]["self"] is False

    def test_no_self_entry_when_workspace_elsewhere(self, self_env, monkeypatch):
        ported_common.set_workspace_root(self_env / "other")
        app = Flask("test_self_reflection_2")
        app.secret_key = "test"
        app.config["STORAGE_PATHS"] = {
            "data_dir": self_env / "data",
            "prompts_dir": self_env / "prompts",
            "responses_dir": self_env / "responses",
            "log_dir": self_env / "logs",
        }
        register_routes(app)
        data = app.test_client().get("/api/projects").get_json()
        by_name = {p["name"]: p for p in data["projects"]}
        # Flag is about the path, not the active workspace:
        assert by_name["Kucatoo-Code"]["self"] is True
        assert by_name["Kucatoo-Code"]["active"] is False
        assert by_name["Other"]["active"] is True
