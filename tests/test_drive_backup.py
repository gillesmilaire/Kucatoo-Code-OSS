"""
Offline tests for the "Backup to Drive" routes
(``model_harness/web/routes_drive.py``).

Covers: /api/drive/status unconfigured/unconnected, /api/drive/backup
when not connected (``not_connected``), path validation (outside-workspace
rejected, same rules as routes_files), a fully mocked happy path (token
refresh, folder find-or-create and multipart upload all monkeypatched)
asserting the zip contains the selected file, and the connect redirect
when Google is configured.

All Google HTTP is monkeypatched — nothing leaves the machine. The
workspace is pinned to tmp_path (same pattern as test_files_routes.py).
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
import zipfile

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_files_routes.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_drive, routes_workspaces
from model_harness.web.routes import register_routes


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Isolated workspace root + data dir; module state restored after."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_drive_dir = routes_drive._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    routes_drive.set_data_dir(data_dir)
    ported_common.set_workspace_root(workspace)
    yield {"ws": workspace, "data_dir": data_dir, "tmp": tmp_path}
    routes_workspaces._DATA_DIR = prev_data_dir
    routes_drive._DATA_DIR = prev_drive_dir
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    flask_app = Flask("test_drive_backup")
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


@pytest.fixture
def seeded(ws_env):
    ws = ws_env["ws"]
    (ws / "hello.txt").write_text("hello world", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "note.md").write_text("# notes\n", encoding="utf-8")
    return ws_env


@pytest.fixture
def google_configured(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")


def _write_token(ws_env, **overrides):
    token = {
        "access_token": "stale-access",
        "refresh_token": "refresh-123",
        "expires_at": int(time.time()) - 60,  # expired -> forces refresh
        "id_token": "",
    }
    token.update(overrides)
    ws_env["data_dir"].mkdir(parents=True, exist_ok=True)
    (ws_env["data_dir"] / "drive_token.json").write_text(
        json.dumps(token), encoding="utf-8"
    )
    return token


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")


# ──────────────────────────────────────────────────────────────────────
# Status
# ──────────────────────────────────────────────────────────────────────

class TestStatus:
    def test_unconfigured_unconnected(self, client, ws_env, monkeypatch):
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
        data = client.get("/api/drive/status").get_json()
        assert data["ok"] is True
        assert data["configured"] is False
        assert data["connected"] is False
        assert data["email"] is None
        assert data["folder"] is None

    def test_connected_with_email(self, client, ws_env, google_configured):
        import base64
        payload = base64.urlsafe_b64encode(
            json.dumps({"email": "op@example.com"}).encode()
        ).decode().rstrip("=")
        _write_token(ws_env, id_token=f"hdr.{payload}.sig")
        data = client.get("/api/drive/status").get_json()
        assert data["configured"] is True
        assert data["connected"] is True
        assert data["email"] == "op@example.com"
        assert data["folder"] == "Kucatoo-Code Backups"


# ──────────────────────────────────────────────────────────────────────
# Connect / callback
# ──────────────────────────────────────────────────────────────────────

class TestConnect:
    def test_connect_not_configured(self, client, ws_env, monkeypatch):
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
        resp = client.get("/api/drive/connect")
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "not_configured"

    def test_connect_redirects_to_google(self, ws_env, google_configured):
        # App built *after* the env vars are set so the OAuth client
        # registers (explicit endpoints -> no discovery fetch).
        flask_app = Flask("test_drive_connect")
        flask_app.secret_key = "test"
        flask_app.config["STORAGE_PATHS"] = {"data_dir": ws_env["data_dir"]}
        register_routes(flask_app)
        resp = flask_app.test_client().get("/api/drive/connect")
        assert resp.status_code == 302
        location = resp.headers["Location"]
        assert location.startswith(routes_drive.AUTHORIZE_URL)
        assert "scope=" in location and "drive" in location
        assert "access_type=offline" in location
        assert "prompt=consent" in location

    def test_connect_exempt_from_api_guard(self, ws_env, google_configured,
                                           monkeypatch):
        """connect/callback are browser navigations — they can't carry a
        Bearer token, so the API guard exempts them even under enforcement."""
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY",
                           "pk_test_" + "aG9zdC5leGFtcGxlJ")  # host.example$
        flask_app = Flask("test_drive_exempt")
        flask_app.secret_key = "test"
        flask_app.config["STORAGE_PATHS"] = {"data_dir": ws_env["data_dir"]}
        register_routes(flask_app)
        resp = flask_app.test_client().get("/api/drive/connect")
        assert resp.status_code == 302  # NOT 401

    def test_reconnect_requires_auth_once_connected(
            self, ws_env, google_configured, monkeypatch):
        """Anti-hijack: with a token stored, an unauthenticated caller may
        not restart the OAuth flow (would retarget backups)."""
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY",
                           "pk_test_" + "aG9zdC5leGFtcGxlJ")
        ws_env["data_dir"].mkdir(parents=True, exist_ok=True)
        (ws_env["data_dir"] / "drive_token.json").write_text(
            '{"refresh_token": "x", "access_token": "y"}', encoding="utf-8")
        flask_app = Flask("test_drive_reconnect")
        flask_app.secret_key = "test"
        flask_app.config["STORAGE_PATHS"] = {"data_dir": ws_env["data_dir"]}
        register_routes(flask_app)
        resp = flask_app.test_client().get("/api/drive/connect")
        assert resp.status_code == 401


# ──────────────────────────────────────────────────────────────────────
# Backup
# ──────────────────────────────────────────────────────────────────────

class TestBackup:
    def test_not_connected(self, client, seeded, google_configured):
        resp = client.post("/api/drive/backup",
                           json={"paths": ["hello.txt"]})
        assert resp.status_code == 409
        assert resp.get_json()["error"] == "not_connected"

    def test_not_configured(self, client, seeded, monkeypatch):
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
        _write_token(seeded)
        resp = client.post("/api/drive/backup",
                           json={"paths": ["hello.txt"]})
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "not_configured"

    def test_no_valid_paths(self, client, seeded, google_configured):
        _write_token(seeded)
        # Outside-workspace traversal is rejected by routes_files._resolve,
        # exactly like the local backup/zip endpoints.
        resp = client.post(
            "/api/drive/backup",
            json={"paths": ["../../outside.txt", "../escape"]},
        )
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "No valid paths specified."

    def test_empty_paths(self, client, seeded, google_configured):
        _write_token(seeded)
        resp = client.post("/api/drive/backup", json={"paths": []})
        assert resp.status_code == 400

    def test_happy_path(self, client, seeded, google_configured, monkeypatch):
        _write_token(seeded)
        calls = {}

        def fake_post(url, **kwargs):
            if url == routes_drive.TOKEN_URL:
                calls["refresh"] = kwargs.get("data")
                return _FakeResponse(200, {
                    "access_token": "fresh-access",
                    "expires_in": 3600,
                })
            if url == routes_drive.DRIVE_FILES_URL:
                calls["create_folder"] = kwargs.get("json")
                return _FakeResponse(200, {"id": "folder-1"})
            if url == routes_drive.DRIVE_UPLOAD_URL:
                calls["upload"] = kwargs
                return _FakeResponse(200, {"id": "file-1", "name": "x"})
            raise AssertionError(f"unexpected POST {url}")

        def fake_get(url, **kwargs):
            assert url == routes_drive.DRIVE_FILES_URL
            calls["find_folder"] = kwargs.get("params")
            # No folder found -> forces the create branch.
            return _FakeResponse(200, {"files": []})

        monkeypatch.setattr(routes_drive.requests, "post", fake_post)
        monkeypatch.setattr(routes_drive.requests, "get", fake_get)

        resp = client.post("/api/drive/backup",
                           json={"paths": ["hello.txt", "sub"]})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["file_id"] == "file-1"
        assert data["folder"] == "Kucatoo-Code Backups"
        assert data["name"].startswith("kucatoo-backup-")
        assert data["name"].endswith(".zip")
        assert data["size"] > 0
        assert data["web_view_link"] == "https://drive.google.com/file/d/file-1/view"

        # Expired token -> refresh happened with the stored refresh_token.
        assert calls["refresh"]["refresh_token"] == "refresh-123"
        assert calls["refresh"]["grant_type"] == "refresh_token"
        # Folder was searched for, then created.
        assert "Kucatoo-Code Backups" in calls["find_folder"]["q"]
        assert calls["create_folder"]["name"] == "Kucatoo-Code Backups"

        # The multipart upload body carries a zip with the selected files.
        body = calls["upload"]["data"]
        assert b'Content-Type: application/zip' in body
        assert calls["upload"]["headers"]["Authorization"] == \
            "Bearer fresh-access"
        start = body.index(b"PK\x03\x04")
        end = body.rindex(b"\r\n--")
        with zipfile.ZipFile(io.BytesIO(body[start:end])) as zf:
            names = set(zf.namelist())
        assert "hello.txt" in names
        assert "sub/note.md" in names

        # The refreshed token was persisted (refresh_token kept).
        stored = json.loads(
            (seeded["data_dir"] / "drive_token.json").read_text("utf-8")
        )
        assert stored["access_token"] == "fresh-access"
        assert stored["refresh_token"] == "refresh-123"

    def test_upload_failure_is_json_error(self, client, seeded,
                                          google_configured, monkeypatch):
        _write_token(seeded, expires_at=int(time.time()) + 3600)

        import requests as real_requests

        def failing_get(url, **kwargs):
            raise real_requests.ConnectionError("offline")

        monkeypatch.setattr(routes_drive.requests, "get", failing_get)
        resp = client.post("/api/drive/backup", json={"paths": ["hello.txt"]})
        assert resp.status_code == 502
        assert resp.get_json()["ok"] is False
