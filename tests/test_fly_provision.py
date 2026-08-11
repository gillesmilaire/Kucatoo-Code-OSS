"""
Offline tests for the fly.io client-VM routes
(``model_harness/web/routes_fly.py``).

Covers:
- ``GET /api/fly/apps`` — JSON parsing (preferred), text-table fallback,
  CLI-missing and CLI-error fail-open behaviour.
- ``POST /api/fly/provision`` — name normalization/validation, prefix
  enforcement, step sequence (apps create → volumes create → background
  deploy), idempotent "already exists" handling, step-failure reporting.
- ``GET /api/fly/provision-status/<name>`` — shape and process reaping.
- ``POST /api/fly/destroy`` — prefix guard, own-app guard, confirm guard,
  happy path (``apps destroy <app> --yes``).
- Guests are blocked (403), the default friction-free setup works.

No real flyctl invocations: the subprocess runner is monkeypatched.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_sites_routes.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import routes_fly
from model_harness.web.routes import register_routes

SAMPLE_JSON = (
    '[{"Name": "kucatoo-code", "Status": "deployed", "CurrentRelease": '
    '{"CreatedAt": "2026-08-06T12:07:52Z"}}, '
    '{"Name": "kucatoo-client-a", "Status": "deployed", "CurrentRelease": null}]'
)

SAMPLE_TEXT = (
    " NAME            │ OWNER    │ STATUS   │ LATEST DEPLOY    \n"
    " kucatoo-code    │ personal │ deployed │ Aug 6 2026 12:07 \n"
    " kucatoo-client-a│ personal │ deployed │                  \n"
)


@pytest.fixture
def calls():
    """Recorded flyctl invocations + a queue of scripted (rc, out) replies."""
    record = {"args": [], "replies": []}

    def runner(args, timeout=30):
        record["args"].append(list(args))
        if record["replies"]:
            return record["replies"].pop(0)
        return 0, "ok"

    record["runner"] = runner
    return record


@pytest.fixture
def app(monkeypatch, tmp_path, calls):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    # Point flyctl at a real file so the CLI is "available".
    monkeypatch.setenv("FLYCTL_PATH", sys.executable)
    monkeypatch.setattr(routes_fly, "_run_flyctl", calls["runner"])
    flask_app = Flask("test_fly")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


class _FakeProc:
    """Popen stand-in: poll() returns the scripted exit codes in order,
    then keeps returning the last one (None = still running)."""

    def __init__(self, codes):
        self._codes = list(codes)
        self._last = None

    def poll(self):
        if self._codes:
            self._last = self._codes.pop(0)
        return self._last


def _fake_popen(codes):
    def popen(name, log_file):
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("deploying\nline2\n", encoding="utf-8")
        proc = _FakeProc(codes)
        return proc
    return popen


# ──────────────────────────────────────────────────────────────────────
# GET /api/fly/apps
# ──────────────────────────────────────────────────────────────────────

class TestListApps:
    def test_json_parsing(self, client, calls):
        calls["replies"].append((0, SAMPLE_JSON))
        data = client.get("/api/fly/apps").get_json()
        assert data["ok"] is True
        assert data["cli"] == "available"
        assert calls["args"] == [["apps", "list", "--json"]]
        by_name = {a["name"]: a for a in data["apps"]}
        assert by_name["kucatoo-code"]["status"] == "deployed"
        assert by_name["kucatoo-code"]["latest_deploy"] == "2026-08-06T12:07:52Z"
        assert by_name["kucatoo-code"]["created_at"] is None
        assert by_name["kucatoo-client-a"]["latest_deploy"] is None

    def test_text_fallback(self, client, calls):
        calls["replies"].extend([(1, "unknown flag: --json"), (0, SAMPLE_TEXT)])
        data = client.get("/api/fly/apps").get_json()
        assert data["ok"] is True
        assert calls["args"] == [["apps", "list", "--json"], ["apps", "list"]]
        apps = {a["name"]: a for a in data["apps"]}
        assert apps["kucatoo-code"]["status"] == "deployed"
        assert apps["kucatoo-code"]["latest_deploy"] == "Aug 6 2026 12:07"
        assert apps["kucatoo-client-a"]["latest_deploy"] is None

    def test_cli_missing(self, client, monkeypatch):
        monkeypatch.setenv("FLYCTL_PATH", "/nonexistent/flyctl.exe")
        data = client.get("/api/fly/apps").get_json()
        assert data == {"ok": True, "apps": [], "cli": "missing"}

    def test_cli_error_fails_open(self, client, calls):
        calls["replies"].extend([(1, "x"), (1, "boom")])
        resp = client.get("/api/fly/apps")
        assert resp.status_code == 500
        data = resp.get_json()
        assert data["ok"] is False
        assert "boom" in data["error"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/fly/provision
# ──────────────────────────────────────────────────────────────────────

class TestProvision:
    def test_bad_name_rejected(self, client):
        resp = client.post("/api/fly/provision", json={"name": "!!!"})
        assert resp.status_code == 400

    def test_prefix_enforced(self, client):
        resp = client.post("/api/fly/provision", json={"name": "other-app"})
        assert resp.status_code == 400
        assert "kucatoo-" in resp.get_json()["error"]

    def test_happy_path_step_sequence(self, client, calls, monkeypatch):
        monkeypatch.setattr(routes_fly, "_popen_deploy", _fake_popen([0]))
        resp = client.post("/api/fly/provision",
                           json={"name": "Kucatoo-Client-Acme"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["name"] == "kucatoo-client-acme"
        assert data["deploy"] == "started"
        assert calls["args"] == [
            ["apps", "create", "kucatoo-client-acme"],
            ["volumes", "create", "data", "--size", "10",
             "-a", "kucatoo-client-acme", "-r", "fra", "--yes"],
        ]
        # Status endpoint reaps the finished process.
        status = client.get(
            "/api/fly/provision-status/kucatoo-client-acme").get_json()
        assert status["ok"] is True
        assert status["deploy"] == "done"
        assert status["log_tail"] == ["deploying", "line2"]

    def test_already_exists_is_idempotent(self, client, calls, monkeypatch):
        monkeypatch.setattr(routes_fly, "_popen_deploy", _fake_popen([None, 1]))
        calls["replies"].extend([
            (1, "Error app already exists"),
            (1, "volume already exists"),
        ])
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-a"})
        data = resp.get_json()
        assert data["ok"] is True
        assert any("already exists" in n for n in data["notes"])
        # Still running (first poll returns None).
        status = client.get("/api/fly/provision-status/kucatoo-client-a")
        assert status.get_json()["deploy"] == "running"
        # Second poll: exit code 1 → failed, log tail included.
        status = client.get("/api/fly/provision-status/kucatoo-client-a")
        assert status.get_json()["deploy"] == "failed"

    def test_step_failure_reported(self, client, calls):
        calls["replies"].append((1, "org limit reached"))
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-x"})
        assert resp.status_code == 500
        data = resp.get_json()
        assert data["ok"] is False
        assert "create app" in data["error"]
        assert "org limit reached" in data["error"]

    def test_status_unknown_name_404(self, client):
        resp = client.get("/api/fly/provision-status/kucatoo-nope")
        assert resp.status_code == 404


# ──────────────────────────────────────────────────────────────────────
# POST /api/fly/destroy
# ──────────────────────────────────────────────────────────────────────

class TestDestroy:
    def test_wrong_prefix_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "other-app", "confirm": "other-app"})
        assert resp.status_code == 400
        assert calls["args"] == []

    def test_own_app_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "kucatoo-code", "confirm": "kucatoo-code"})
        assert resp.status_code == 400
        assert "operator" in resp.get_json()["error"]
        assert calls["args"] == []

    def test_confirm_mismatch_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "kucatoo-client-a", "confirm": "nope"})
        assert resp.status_code == 400
        assert calls["args"] == []

    def test_happy_path(self, client, calls):
        resp = client.post(
            "/api/fly/destroy",
            json={"app": "kucatoo-client-a", "confirm": "kucatoo-client-a"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert calls["args"] == [["apps", "destroy", "kucatoo-client-a", "--yes"]]


# ──────────────────────────────────────────────────────────────────────
# Auth: guests blocked, friction-free default works
# ──────────────────────────────────────────────────────────────────────

class TestAuth:
    def test_guest_blocked(self, monkeypatch, tmp_path):
        from model_harness.web import auth as web_auth
        from model_harness.web import guests as web_guests

        monkeypatch.setenv("API_TOKEN", "owner-token-xyz")
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("FLYCTL_PATH", "/nonexistent/flyctl.exe")
        web_guests.set_db_path(tmp_path / "data")
        flask_app = Flask("test_fly_guest")
        flask_app.secret_key = "test"
        flask_app.config["STORAGE_PATHS"] = {
            "data_dir": tmp_path / "data",
            "prompts_dir": tmp_path / "prompts",
            "responses_dir": tmp_path / "responses",
            "log_dir": tmp_path / "logs",
        }
        web_auth.init_auth(flask_app)
        register_routes(flask_app)
        c = flask_app.test_client()
        record = web_guests.create()
        resp = c.get("/api/fly/apps",
                     headers={"Authorization": f"Bearer {record['token']}"})
        assert resp.status_code == 403
        assert resp.get_json()["error"] == "guest_forbidden"

    def test_default_unauthenticated_works(self, client):
        # conftest forces CLERK_REQUIRE_SIGNIN=false: no token needed.
        resp = client.get("/api/fly/apps")
        assert resp.status_code == 200
