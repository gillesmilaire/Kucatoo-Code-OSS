"""
Offline tests for the 2026-08-11 production-hardening pass.

Covers:
- run_webapp.main() server selection: ENVIRONMENT=production -> waitress,
  anything else -> the werkzeug dev server (app.run). Heavy imports are
  stubbed via sys.modules; nothing binds a socket.
- Voice WS proxy connect-time auth (voice_ws_server.py):
  API_TOKEN match accepted, Clerk session JWT accepted (verify_token
  monkeypatched), wrong/missing credential rejected, and the
  no-auth-configured passthrough (fully local dev stays open).

Everything runs offline: no sockets, no network.
"""

from __future__ import annotations

import os
import sys
import types

import pytest

# Make the project root importable (same pattern as test_clerk_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import voice_ws_server

# Env vars that feed the auth predicate — cleared around every test so the
# developer's real shell environment can't leak in.
AUTH_ENV_VARS = (
    "API_TOKEN",
    "GOOGLE_CLIENT_ID",
    "CLERK_PUBLISHABLE_KEY",
    "VITE_CLERK_PUBLISHABLE_KEY",
    "CLERK_REQUIRE_SIGNIN",
)


@pytest.fixture(autouse=True)
def _clean_auth_env(monkeypatch):
    for name in AUTH_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


# ──────────────────────────────────────────────────────────────────────
# run_webapp server selection
# ──────────────────────────────────────────────────────────────────────

def _run_main(monkeypatch, env_environment=None):
    """Invoke run_webapp.main() with all side effects stubbed out.

    Returns {"waitress": kwargs|None, "app_run": kwargs|None} recording
    which serving path was taken.
    """
    calls = {"waitress": None, "app_run": None}

    class _StubApp:
        config = {"API_TOKEN": None}

        @staticmethod
        def run(**kwargs):
            calls["app_run"] = kwargs

    stub_app_module = types.ModuleType("model_harness.web.app")
    stub_app_module.app = _StubApp

    stub_waitress = types.ModuleType("waitress")

    def _serve(app, **kwargs):
        calls["waitress"] = kwargs

    stub_waitress.serve = _serve

    monkeypatch.setitem(sys.modules, "model_harness.web.app", stub_app_module)
    # The real voice_ws_server is already imported at module top, so a
    # sys.modules stub would be shadowed by the package attribute — patch
    # ensure_started directly instead.
    monkeypatch.setattr(
        voice_ws_server, "ensure_started", lambda **kwargs: None)
    monkeypatch.setitem(sys.modules, "waitress", stub_waitress)

    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "5000")
    if env_environment is None:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("ENVIRONMENT", env_environment)

    import run_webapp
    run_webapp.main()
    return calls


def test_production_uses_waitress(monkeypatch):
    calls = _run_main(monkeypatch, env_environment="production")
    assert calls["app_run"] is None
    assert calls["waitress"] is not None
    assert calls["waitress"]["host"] == "127.0.0.1"
    assert calls["waitress"]["port"] == 5000
    assert calls["waitress"]["threads"] == 8


def test_dev_uses_werkzeug(monkeypatch):
    calls = _run_main(monkeypatch, env_environment=None)
    assert calls["waitress"] is None
    assert calls["app_run"] is not None
    assert calls["app_run"]["host"] == "127.0.0.1"
    assert calls["app_run"]["port"] == 5000
    assert calls["app_run"]["threaded"] is True


def test_other_environment_value_uses_werkzeug(monkeypatch):
    calls = _run_main(monkeypatch, env_environment="staging")
    assert calls["waitress"] is None
    assert calls["app_run"] is not None


# ──────────────────────────────────────────────────────────────────────
# Voice WS auth predicate
# ──────────────────────────────────────────────────────────────────────

class TestVoiceWsAuth:
    def test_no_auth_configured_allows_everything(self):
        assert voice_ws_server._ws_auth_required() is False
        # When nothing is configured the credential check is never even
        # consulted, but it must not grant anything spurious either.
        assert voice_ws_server._ws_credential_ok(None) is False

    def test_api_token_match_accepted(self, monkeypatch):
        monkeypatch.setenv("API_TOKEN", "secret-token")
        assert voice_ws_server._ws_auth_required() is True
        assert voice_ws_server._ws_credential_ok("secret-token") is True

    def test_wrong_token_rejected(self, monkeypatch):
        monkeypatch.setenv("API_TOKEN", "secret-token")
        assert voice_ws_server._ws_credential_ok("nope") is False
        assert voice_ws_server._ws_credential_ok(None) is False
        assert voice_ws_server._ws_credential_ok("") is False

    def test_clerk_jwt_accepted(self, monkeypatch):
        # Clerk sign-in enforced -> auth required even without API_TOKEN.
        from model_harness.web import auth_clerk
        monkeypatch.setattr(auth_clerk, "require_signin", lambda: True)
        monkeypatch.setattr(
            auth_clerk, "verify_token", lambda tok: tok == "valid-jwt")
        assert voice_ws_server._ws_auth_required() is True
        assert voice_ws_server._ws_credential_ok("valid-jwt") is True
        assert voice_ws_server._ws_credential_ok("bad-jwt") is False
        assert voice_ws_server._ws_credential_ok(None) is False

    def test_clerk_verify_failure_falls_back(self, monkeypatch):
        # A dead JWKS endpoint (verify_token -> False) must not grant.
        from model_harness.web import auth_clerk
        monkeypatch.setenv("API_TOKEN", "secret-token")
        monkeypatch.setattr(auth_clerk, "verify_token", lambda tok: False)
        assert voice_ws_server._ws_credential_ok("secret-token") is True
        assert voice_ws_server._ws_credential_ok("anything-else") is False

    def test_google_oauth_alone_requires_auth(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
        assert voice_ws_server._ws_auth_required() is True
