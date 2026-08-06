"""
Offline tests for role-based auth (owner / token / guest / none).

Covers:
- Role resolution and the /api/* guard for each role and combination.
- The AUTH_TOKEN_ENABLED runtime toggle (settings file beats env).
- Page gating: gate page only when Google OAuth is configured.
- /api/auth/me introspection and the owner-only settings/guest routes.

Everything runs offline against throwaway storage dirs; OAuth callback is
tested with a mocked authlib.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import guests as web_guests
from model_harness.web import routes as web_routes
from model_harness.web.routes import register_routes
from model_harness.web.auth_google import init_google_auth

TOKEN = "test-token-abc123"
GUEST_LABEL = "demo"


def _make_app(tmp_path):
    app = Flask("test_auth_roles")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    app.config["DATA_DIR_PATH"] = tmp_path / "data"
    web_guests.set_db_path(tmp_path / "data")
    init_google_auth(app)
    web_auth.init_auth(app)
    register_routes(app)
    return app


@pytest.fixture
def app_token(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.setenv("API_TOKEN", TOKEN)
    return _make_app(tmp_path)


@pytest.fixture
def app_oauth(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "dummy-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "dummy-secret")
    monkeypatch.setenv("ALLOWED_EMAILS", "owner@example.com")
    monkeypatch.delenv("API_TOKEN", raising=False)
    return _make_app(tmp_path)


@pytest.fixture
def app_local(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("API_TOKEN", raising=False)
    return _make_app(tmp_path)


@pytest.fixture
def client(app_token):
    return app_token.test_client()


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
# Role guard on /api/*
# ──────────────────────────────────────────────────────────────────────

class TestRoleGuard:
    def test_token_role_passes(self, client):
        resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        assert resp.get_json()["role"] == "token"

    def test_no_role_is_401(self, client):
        resp = client.get("/api/auth/me")
        assert resp.status_code == 401

    def test_guest_role_passes(self, client):
        record = web_guests.create(GUEST_LABEL)
        resp = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {record['token']}"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["role"] == "guest"
        assert data["guest"]["label"] == GUEST_LABEL

    def test_guest_blocked_prefixes_403(self, client):
        record = web_guests.create()
        for path in ("/api/vision/status", "/api/video/status"):
            resp = client.get(
                path, headers={"Authorization": f"Bearer {record['token']}"})
            assert resp.status_code == 403
            assert resp.get_json()["error"] == "guest_forbidden"

    def test_token_not_blocked_prefixes(self, client):
        resp = client.get("/api/vision/status",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code != 403


# ──────────────────────────────────────────────────────────────────────
# Token toggle
# ──────────────────────────────────────────────────────────────────────

class TestTokenToggle:
    def test_toggle_off_disables_token_role(self, client, tmp_path):
        web_auth.set_token_auth_enabled(False, tmp_path / "data")
        resp = client.get("/api/auth/me",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 401
        web_auth.set_token_auth_enabled(True, tmp_path / "data")
        resp = client.get("/api/auth/me",
                          headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200

    def test_settings_route_owner_only(self, client):
        resp = client.post("/api/auth/settings",
                           headers={"Authorization": f"Bearer {TOKEN}"},
                           json={"token_enabled": False})
        assert resp.status_code == 403

    def test_settings_route_owner_ok(self, client):
        with client.session_transaction() as sess:
            sess["user"] = {"email": "owner@example.com"}
        resp = client.post("/api/auth/settings",
                           json={"token_enabled": False})
        assert resp.status_code == 200
        assert resp.get_json()["settings"]["token_enabled"] is False
        client.post("/api/auth/settings", json={"token_enabled": True})


# ──────────────────────────────────────────────────────────────────────
# Page gating (only with OAuth configured)
# ──────────────────────────────────────────────────────────────────────

class TestPageGate:
    def test_no_gate_without_oauth(self, client, fake_harness):
        resp = client.get("/")
        assert resp.status_code == 200

    def test_gate_when_oauth_configured(self, app_oauth):
        resp = app_oauth.test_client().get("/")
        assert resp.status_code == 302
        assert "/auth/login" in resp.headers["Location"]

    def test_gate_page_renders(self, app_oauth):
        resp = app_oauth.test_client().get("/auth/login")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Sign in with Google" in html
        assert 'name="token"' in html

    def test_gate_passes_with_token(self, app_oauth, fake_harness):
        record = web_guests.create()
        resp = app_oauth.test_client().get(f"/?token={record['token']}")
        assert resp.status_code == 200


# ──────────────────────────────────────────────────────────────────────
# OAuth callback (mocked authlib)
# ──────────────────────────────────────────────────────────────────────

class TestOAuthCallback:
    def test_allowed_email_becomes_owner(self, app_oauth, monkeypatch):
        from model_harness.web import auth_google

        class FakeGoogle:
            def authorize_access_token(self):
                return {"userinfo": {"email": "owner@example.com", "name": "Owner"}}

        monkeypatch.setattr(auth_google.oauth, "google", FakeGoogle())
        with app_oauth.test_client() as c:
            c.get("/auth/callback")
            resp = c.get("/api/auth/me")
            assert resp.get_json()["role"] == "owner"
            assert resp.get_json()["email"] == "owner@example.com"

    def test_stranger_rejected(self, app_oauth, monkeypatch):
        from model_harness.web import auth_google

        class FakeGoogle:
            def authorize_access_token(self):
                return {"userinfo": {"email": "stranger@example.com"}}

        monkeypatch.setattr(auth_google.oauth, "google", FakeGoogle())
        resp = app_oauth.test_client().get("/auth/callback")
        assert resp.status_code == 403


# ──────────────────────────────────────────────────────────────────────
# Fully local mode (no API_TOKEN, no OAuth) resolves as owner
# ──────────────────────────────────────────────────────────────────────

class TestLocalMode:
    def test_local_resolves_owner(self, app_local):
        resp = app_local.test_client().get("/api/auth/me")
        assert resp.status_code == 200
        assert resp.get_json()["role"] == "owner"

    def test_local_can_manage_guests(self, app_local):
        client = app_local.test_client()
        resp = client.post("/api/guests", json={"label": "loc"})
        assert resp.status_code == 200
        listing = client.get("/api/guests").get_json()["guests"]
        assert len(listing) == 1
