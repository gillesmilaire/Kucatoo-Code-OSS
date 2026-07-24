"""
Offline tests for the optional API token authentication.

Covers:
- ``model_harness.web.auth`` — the ``/api/*`` guard (Bearer header and
  ``?token=`` query param), constant-time comparison, the
  exposed-without-auth startup warning.
- The real Flask routes: a representative read route (``/api/history``,
  which needs no harness) and ``POST /api/server/stop`` with the shutdown
  thread neutralized, plus the index page's token injection.
- ``server_manager.py`` — the ``MANAGER_TOKEN`` check (unit + in-process
  HTTP adapter).

Everything runs offline against throwaway storage dirs; the harness is
never booted.
"""

from __future__ import annotations

import hmac
import os
import sys
import threading
import urllib.error

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_server_manager.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server_manager as sm
from model_harness.web import auth as web_auth
from model_harness.web import routes as web_routes
from model_harness.web.routes import register_routes

TOKEN = "test-token-abc123"


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

def _make_app(tmp_path):
    """A real Flask app with the real routes, but throwaway storage."""
    app = Flask("test_api_auth")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    web_auth.init_auth(app)
    register_routes(app)
    return app


@pytest.fixture
def app_open(monkeypatch, tmp_path):
    """App with API_TOKEN unset — historical no-auth behavior."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    return _make_app(tmp_path)


@pytest.fixture
def app_locked(monkeypatch, tmp_path):
    """App with API_TOKEN set — all /api/* routes guarded."""
    monkeypatch.setenv("API_TOKEN", TOKEN)
    return _make_app(tmp_path)


@pytest.fixture
def no_real_shutdown(monkeypatch):
    """Neutralize /api/server/stop's delayed thread (it calls os._exit)."""
    started = []

    class FakeThread:
        def __init__(self, target=None, daemon=None, **kwargs):
            self._target = target

        def start(self):
            started.append(self._target)

    monkeypatch.setattr(threading, "Thread", FakeThread)
    return started


class _FakeHarness:
    """Just enough harness for the index route to render."""

    class config:
        default_model = "fake-model"

    registry: dict = {}

    def list_models(self):
        return ["fake-model"]


@pytest.fixture
def fake_harness(monkeypatch):
    monkeypatch.setattr(web_routes, "get_harness", lambda: _FakeHarness())


# ──────────────────────────────────────────────────────────────────────
# Open by default (API_TOKEN unset)
# ──────────────────────────────────────────────────────────────────────

class TestOpenByDefault:
    def test_read_route_open(self, app_open):
        client = app_open.test_client()
        resp = client.get("/api/history")
        assert resp.status_code == 200
        assert resp.get_json() == {"entries": []}

    def test_stop_route_open(self, app_open, no_real_shutdown):
        client = app_open.test_client()
        resp = client.post("/api/server/stop")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        assert len(no_real_shutdown) == 1  # shutdown thread was scheduled


# ──────────────────────────────────────────────────────────────────────
# Token required (API_TOKEN set)
# ──────────────────────────────────────────────────────────────────────

class TestTokenRequired:
    def test_read_route_rejects_missing_token(self, app_locked):
        assert app_locked.test_client().get("/api/history").status_code == 401

    def test_read_route_rejects_wrong_token(self, app_locked):
        client = app_locked.test_client()
        resp = client.get(
            "/api/history",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert resp.status_code == 401
        body = resp.get_json()
        assert body["ok"] is False
        assert "unauthorized" in body["error"]

    def test_read_route_rejects_non_bearer_scheme(self, app_locked):
        client = app_locked.test_client()
        resp = client.get(
            "/api/history", headers={"Authorization": f"Token {TOKEN}"}
        )
        assert resp.status_code == 401

    def test_read_route_accepts_bearer_header(self, app_locked):
        client = app_locked.test_client()
        resp = client.get(
            "/api/history",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200

    def test_read_route_accepts_query_param(self, app_locked):
        # The ?token= path exists for header-less clients (SSE EventSource).
        client = app_locked.test_client()
        resp = client.get(f"/api/history?token={TOKEN}")
        assert resp.status_code == 200

    def test_stop_route_rejects_missing_token(self, app_locked, no_real_shutdown):
        resp = app_locked.test_client().post("/api/server/stop")
        assert resp.status_code == 401
        assert no_real_shutdown == []  # no shutdown thread scheduled

    def test_stop_route_accepts_valid_token(self, app_locked, no_real_shutdown):
        client = app_locked.test_client()
        resp = client.post(
            "/api/server/stop",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        assert len(no_real_shutdown) == 1

    def test_query_route_guarded_before_body_validation(self, app_locked):
        # /api/query would need the harness; the guard must fire first.
        resp = app_locked.test_client().post("/api/query", json={})
        assert resp.status_code == 401

    def test_pages_stay_open(self, app_locked):
        # Pages/static are not /api/* — the UI must load so the user can
        # enter the token.
        assert app_locked.test_client().get("/help").status_code == 200


# ──────────────────────────────────────────────────────────────────────
# Constant-time comparison
# ──────────────────────────────────────────────────────────────────────

class TestCompareDigest:
    def test_compare_digest_used(self, app_locked, monkeypatch):
        calls = []
        real = hmac.compare_digest

        def spy(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(web_auth.hmac, "compare_digest", spy)
        client = app_locked.test_client()
        resp = client.get(
            "/api/history",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200
        assert calls, "hmac.compare_digest was not used for the token check"
        assert calls[0] == (TOKEN.encode(), TOKEN.encode())

    def test_unit_token_matches(self):
        assert web_auth.token_matches(TOKEN, TOKEN) is True
        assert web_auth.token_matches("nope", TOKEN) is False
        assert web_auth.token_matches(None, TOKEN) is False
        assert web_auth.token_matches("", TOKEN) is False


# ──────────────────────────────────────────────────────────────────────
# Token extraction / startup warning (unit)
# ──────────────────────────────────────────────────────────────────────

class TestHelpers:
    def test_extract_token_bearer(self):
        assert web_auth.extract_token(f"Bearer {TOKEN}", None) == TOKEN
        assert web_auth.extract_token(f"bearer {TOKEN}", None) == TOKEN

    def test_extract_token_query_fallback(self):
        assert web_auth.extract_token(None, TOKEN) == TOKEN
        assert web_auth.extract_token("Basic xyz", TOKEN) == TOKEN

    def test_extract_token_none(self):
        assert web_auth.extract_token(None, None) is None
        assert web_auth.extract_token("", "") is None
        assert web_auth.extract_token("Basic xyz", None) is None

    def test_configured_token(self, monkeypatch):
        monkeypatch.delenv("API_TOKEN", raising=False)
        assert web_auth.configured_token() is None
        monkeypatch.setenv("API_TOKEN", "   ")
        assert web_auth.configured_token() is None
        monkeypatch.setenv("API_TOKEN", f" {TOKEN} ")
        assert web_auth.configured_token() == TOKEN

    def test_warn_if_exposed(self):
        assert web_auth.warn_if_exposed("0.0.0.0", None) is not None
        assert web_auth.warn_if_exposed("192.168.1.10", None) is not None
        assert web_auth.warn_if_exposed("127.0.0.1", None) is None
        assert web_auth.warn_if_exposed("localhost", None) is None
        assert web_auth.warn_if_exposed("::1", None) is None
        assert web_auth.warn_if_exposed("0.0.0.0", TOKEN) is None


# ──────────────────────────────────────────────────────────────────────
# Index page token injection
# ──────────────────────────────────────────────────────────────────────

class TestIndexPage:
    def test_token_field_rendered_when_auth_on(
        self, app_locked, fake_harness
    ):
        resp = app_locked.test_client().get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'id="apiTokenInput"' in html
        # No valid token on the request -> the token must NOT be injected.
        assert "window.__API_TOKEN__ = null;" in html

    def test_token_injected_only_when_request_authenticated(
        self, app_locked, fake_harness
    ):
        resp = app_locked.test_client().get(f"/?token={TOKEN}")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert f'window.__API_TOKEN__ = "{TOKEN}";' in html

    def test_no_token_field_when_auth_off(self, app_open, fake_harness):
        resp = app_open.test_client().get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'id="apiTokenInput"' not in html
        assert "window.__AUTH_REQUIRED__ = false;" in html


# ──────────────────────────────────────────────────────────────────────
# server_manager.py MANAGER_TOKEN
# ──────────────────────────────────────────────────────────────────────

class TestManagerToken:
    def test_open_when_unset(self, monkeypatch):
        monkeypatch.setattr(sm, "MANAGER_TOKEN", None)
        assert sm.token_valid(None, "") is True

    def test_bearer_and_query_accepted(self, monkeypatch):
        monkeypatch.setattr(sm, "MANAGER_TOKEN", TOKEN)
        assert sm.token_valid(f"Bearer {TOKEN}", "") is True
        assert sm.token_valid(None, f"token={TOKEN}") is True

    def test_wrong_or_missing_rejected(self, monkeypatch):
        monkeypatch.setattr(sm, "MANAGER_TOKEN", TOKEN)
        assert sm.token_valid(None, "") is False
        assert sm.token_valid("Bearer nope", "") is False
        assert sm.token_valid(None, "token=nope") is False

    def test_compare_digest_used(self, monkeypatch):
        monkeypatch.setattr(sm, "MANAGER_TOKEN", TOKEN)
        calls = []
        real = hmac.compare_digest

        def spy(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(sm.hmac, "compare_digest", spy)
        assert sm.token_valid(f"Bearer {TOKEN}", "") is True
        assert calls, "hmac.compare_digest was not used"


class TestManagerHttpAuth:
    """The stdlib HTTP adapter honors MANAGER_TOKEN end to end."""

    @pytest.fixture
    def manager(self, monkeypatch):
        monkeypatch.setattr(sm, "MANAGER_TOKEN", TOKEN)
        # Stub the lifecycle functions so the adapter never touches real
        # processes or the project's PID file.
        monkeypatch.setattr(
            sm, "server_status", lambda *a, **k: {"running": False}
        )
        port = sm_free_port()
        httpd = sm.ThreadingHTTPServer(("127.0.0.1", port), sm.ManagerHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield port
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

    @staticmethod
    def _get(port, path, headers=None):
        req = sm.urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", headers=headers or {}
        )
        try:
            with sm._NO_PROXY_OPENER.open(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_rejected_without_token(self, manager):
        assert self._get(manager, "/server/status") == 401

    def test_accepted_with_query_token(self, manager):
        assert self._get(manager, f"/server/status?token={TOKEN}") == 200

    def test_accepted_with_bearer_header(self, manager):
        status = self._get(
            manager,
            "/server/status",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert status == 200

    def test_unknown_path_with_valid_token_is_404(self, manager):
        # Proves the 401 above comes from auth, not path handling.
        assert self._get(manager, f"/nope?token={TOKEN}") == 404


def sm_free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
