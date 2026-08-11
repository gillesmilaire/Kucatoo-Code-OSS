"""
Offline tests for the optional Clerk authentication (auth_clerk.py).

Covers:
- Frontend-API domain derivation from a synthetic publishable key.
- Bearer-JWT verification against a mocked JWKS (real RSA keypair built
  with cryptography, tokens signed with PyJWT): valid token -> same
  privileges as API_TOKEN; expired/garbage/wrong-key -> falls through to
  the existing logic unchanged.
- JWKS fetch failure fails closed (no access granted, no exception).
- Clerk disabled (no key env) -> everything exactly as before.
- Index page publishable-key injection.

Everything runs offline: the JWKS fetch is always monkeypatched.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask

# Make the project root importable (same pattern as test_api_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import auth_clerk
from model_harness.web import routes as web_routes
from model_harness.web.routes import register_routes

TOKEN = "test-token-abc123"
DOMAIN = "host.example.com"
KID = "test-kid-1"


def _make_pk(domain: str = DOMAIN) -> str:
    """Synthetic publishable key: pk_test_<base64url of '<domain>$'>.

    No padding — mirrors real Clerk keys and exercises the padding fixup.
    """
    segment = base64.urlsafe_b64encode((domain + "$").encode()).decode()
    return "pk_test_" + segment.rstrip("=")


PK = _make_pk()


def _make_keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
    return private_key, {"keys": [jwk]}


def _make_token(private_key, *, exp_offset=300, iss=f"https://{DOMAIN}", kid=KID,
                iat_offset=-10):
    now = int(time.time())
    payload = {"sub": "user_123", "iss": iss, "iat": now + iat_offset,
               "exp": now + exp_offset}
    return jwt.encode(payload, private_key, algorithm="RS256",
                      headers={"kid": kid})


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

def _make_app(tmp_path):
    """A real Flask app with the real routes, but throwaway storage."""
    app = Flask("test_clerk_auth")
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


@pytest.fixture(autouse=True)
def _clear_clerk_state(monkeypatch):
    """Isolate Clerk env + JWKS cache from the rest of the session.

    The developer .env sets VITE_CLERK_PUBLISHABLE_KEY (loaded when the
    web app module is imported), so both names must be explicitly set or
    removed by every test here.
    """
    monkeypatch.delenv("CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("VITE_CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("CLERK_REQUIRE_SIGNIN", raising=False)
    auth_clerk.reset_cache()
    yield
    auth_clerk.reset_cache()


@pytest.fixture
def clerk_keys(monkeypatch):
    """Enable Clerk with the synthetic key and a mocked JWKS endpoint."""
    private_key, jwks = _make_keypair()
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", PK)
    monkeypatch.setattr(auth_clerk, "_fetch_jwks", lambda domain: jwks)
    return private_key


@pytest.fixture
def app_locked(monkeypatch, tmp_path):
    """App with API_TOKEN set — all /api/* routes guarded."""
    monkeypatch.setenv("API_TOKEN", TOKEN)
    return _make_app(tmp_path)


@pytest.fixture
def app_open(monkeypatch, tmp_path):
    """App with API_TOKEN unset — historical no-auth behavior."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    return _make_app(tmp_path)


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
# Domain derivation / configuration helpers
# ──────────────────────────────────────────────────────────────────────

class TestDomainDerivation:
    def test_domain_from_publishable_key(self):
        assert auth_clerk.clerk_domain(PK) == DOMAIN

    def test_domain_tolerates_padding(self):
        padded = "pk_test_" + base64.urlsafe_b64encode(
            (DOMAIN + "$").encode()).decode()
        assert auth_clerk.clerk_domain(padded) == DOMAIN

    def test_domain_malformed_keys(self):
        assert auth_clerk.clerk_domain("pk_test_") is None
        assert auth_clerk.clerk_domain("pk_test_!!!***") is None
        assert auth_clerk.clerk_domain("") is None
        assert auth_clerk.clerk_domain(None) is None

    def test_publishable_key_fallback_chain(self, monkeypatch):
        assert auth_clerk.publishable_key() is None
        assert not auth_clerk.clerk_enabled()
        monkeypatch.setenv("VITE_CLERK_PUBLISHABLE_KEY", " pk_vite ")
        assert auth_clerk.publishable_key() == "pk_vite"
        assert auth_clerk.clerk_enabled()
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_primary")
        assert auth_clerk.publishable_key() == "pk_primary"

    def test_verify_disabled_without_key(self, clerk_keys, monkeypatch):
        # A perfectly valid token verifies to False when no key is set.
        private_key = clerk_keys
        monkeypatch.delenv("CLERK_PUBLISHABLE_KEY", raising=False)
        token = _make_token(private_key)
        assert auth_clerk.verify_token(token) is False


# ──────────────────────────────────────────────────────────────────────
# Request authentication (API_TOKEN set, Clerk enabled)
# ──────────────────────────────────────────────────────────────────────

class TestClerkBearer:
    def test_valid_clerk_jwt_grants_full_access(self, app_locked, clerk_keys):
        token = _make_token(clerk_keys)
        client = app_locked.test_client()
        resp = client.get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        assert resp.get_json() == {"entries": []}

    def test_valid_clerk_jwt_works_without_api_token(self, app_open, clerk_keys):
        # pk-only setup: server is open anyway (friction-free local), and
        # a valid Clerk JWT resolves as the token role just the same.
        token = _make_token(clerk_keys)
        resp = app_open.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200

    def test_expired_jwt_denied(self, app_locked, clerk_keys):
        token = _make_token(clerk_keys, exp_offset=-60)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    def test_garbage_bearer_denied(self, app_locked, clerk_keys):
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": "Bearer not-a-jwt"})
        assert resp.status_code == 401

    def test_wrong_key_denied(self, app_locked, clerk_keys):
        other_key, _ = _make_keypair()  # same kid, different key material
        token = _make_token(other_key)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    def test_wrong_issuer_denied(self, app_locked, clerk_keys):
        token = _make_token(clerk_keys, iss="https://evil.example.com")
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    def test_api_token_path_still_works(self, app_locked, clerk_keys):
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200

    def test_slight_future_iat_accepted(self, app_locked, clerk_keys):
        """Clock-skew leeway: a token minted 'now' by Clerk can carry an
        iat slightly ahead of the local clock."""
        token = _make_token(clerk_keys, iat_offset=30)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200

    def test_far_future_iat_still_denied(self, app_locked, clerk_keys):
        token = _make_token(clerk_keys, iat_offset=3600)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    def test_missing_credentials_still_denied(self, app_locked, clerk_keys):
        assert app_locked.test_client().get("/api/history").status_code == 401

    def test_non_jwt_bearer_never_fetches_jwks(
            self, app_locked, clerk_keys, monkeypatch):
        def boom(domain):
            raise AssertionError("JWKS fetch must not run for non-JWT tokens")

        monkeypatch.setattr(auth_clerk, "_fetch_jwks", boom)
        auth_clerk.reset_cache()
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": "Bearer wrong-token"})
        assert resp.status_code == 401


class TestRequireSignin:
    """CLERK_REQUIRE_SIGNIN makes Clerk authoritative on an otherwise
    friction-free app: /api/* 401s without credentials, a valid Clerk
    session JWT passes, and the flag off leaves behavior untouched."""

    def test_flag_on_denies_anonymous(self, app_open, clerk_keys, monkeypatch):
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        assert app_open.test_client().get("/api/history").status_code == 401

    def test_flag_on_accepts_clerk_jwt(self, app_open, clerk_keys, monkeypatch):
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        token = _make_token(clerk_keys)
        resp = app_open.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200

    def test_flag_off_keeps_friction_free(self, app_open, clerk_keys):
        assert app_open.test_client().get("/api/history").status_code == 200

    def test_flag_on_without_key_is_inert(self, app_open, monkeypatch):
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        # No publishable key configured (autouse fixture deleted it):
        # the flag must not lock anything.
        assert app_open.test_client().get("/api/history").status_code == 200

    def test_google_gate_suppressed_when_clerk_enforces(
            self, app_open, clerk_keys, fake_harness, monkeypatch):
        """Google keys may exist solely for the Drive backup flow — with
        Clerk enforcing sign-in, pages must NOT redirect to the Google
        OIDC gate (the in-app Clerk gate owns the UX)."""
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
        resp = app_open.test_client().get("/")
        assert resp.status_code == 200
        assert "/auth/login" not in (resp.headers.get("Location") or "")
        # API enforcement is unaffected: anonymous API call still 401.
        assert app_open.test_client().get("/api/history").status_code == 401


class TestJwksFailure:
    def test_jwks_fetch_error_fails_closed(
            self, app_locked, monkeypatch, clerk_keys):
        def boom(domain):
            raise ConnectionError("offline")

        monkeypatch.setattr(auth_clerk, "_fetch_jwks", boom)
        auth_clerk.reset_cache()
        token = _make_token(clerk_keys)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401  # no access granted, no exception

    def test_jwks_http_error_fails_closed(
            self, app_locked, monkeypatch, clerk_keys):
        import requests

        def boom(domain):
            raise requests.HTTPError("503 Server Error")

        monkeypatch.setattr(auth_clerk, "_fetch_jwks", boom)
        auth_clerk.reset_cache()
        token = _make_token(clerk_keys)
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    def test_jwks_cache_avoids_refetch(
            self, app_locked, monkeypatch, clerk_keys):
        calls = []
        # Same key material as the clerk_keys fixture — otherwise the
        # signature won't verify against the served JWKS.
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(
            clerk_keys.public_key()))
        jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
        jwks = {"keys": [jwk]}

        def fetch(domain):
            calls.append(domain)
            return jwks

        monkeypatch.setattr(auth_clerk, "_fetch_jwks", fetch)
        auth_clerk.reset_cache()
        token = _make_token(clerk_keys)
        client = app_locked.test_client()
        for _ in range(3):
            resp = client.get(
                "/api/history", headers={"Authorization": f"Bearer {token}"})
            assert resp.status_code == 200
        assert calls == [DOMAIN]  # fetched once, then served from the TTL cache


# ──────────────────────────────────────────────────────────────────────
# Clerk disabled — everything exactly as before
# ──────────────────────────────────────────────────────────────────────

class TestClerkDisabled:
    def test_open_app_stays_open(self, app_open):
        resp = app_open.test_client().get("/api/history")
        assert resp.status_code == 200

    def test_locked_app_rejects_missing_token(self, app_locked):
        assert app_locked.test_client().get("/api/history").status_code == 401

    def test_locked_app_accepts_api_token(self, app_locked):
        resp = app_locked.test_client().get(
            "/api/history", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200


# ──────────────────────────────────────────────────────────────────────
# Index page publishable-key injection
# ──────────────────────────────────────────────────────────────────────

class TestIndexPage:
    def test_key_injected_when_configured(
            self, app_open, clerk_keys, fake_harness):
        resp = app_open.test_client().get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert f'window.CLERK_PUBLISHABLE_KEY = "{PK}";' in html
        assert "js/clerk-auth.js" in html

    def test_null_when_unset(self, app_open, fake_harness):
        resp = app_open.test_client().get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "window.CLERK_PUBLISHABLE_KEY = null;" in html
