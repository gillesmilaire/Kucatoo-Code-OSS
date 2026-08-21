"""
Offline tests for the hosted trial limits (shared-key DeepSeek Flash trial).

A signed-in Clerk user WITHOUT an active subscription is capped to
``deepseek-v4-flash`` on the operator's shared key: 5 queries OR 30
credits (1 credit = $0.01), whichever first, expiring 48 hours after the
first query. The whole
feature is env-gated (``TRIAL_LIMITS_ENABLED``); subscribers bypass the
trial caps (they are governed by their plan's shared-model gate instead),
the API_TOKEN path, guests and local dev are uncapped.

Everything runs offline: Clerk verification is monkeypatched at the
``auth_clerk.verify_token_claims`` seam and /api/query runs against a stub
harness (same pattern as tests/test_multimodal.py).
"""

from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.core.config import DEEPSEEK_V4_FLASH, KIMI_K3
from model_harness.web import auth as web_auth
from model_harness.web import auth_clerk
from model_harness.web import clients as clients_store
from model_harness.web import guests as web_guests
from model_harness.web import routes_query
from model_harness.web.routes import register_routes

TOKEN = "test-token-abc123"
CLERK_JWT = "fake-clerk-jwt"
CLERK_SUB = "user_trial_1"


class StubTrialHarness:
    """Harness stub for the direct-mode streaming path (offline)."""

    def __init__(self) -> None:
        self.registry = {
            DEEPSEEK_V4_FLASH.model_id: DEEPSEEK_V4_FLASH,
            KIMI_K3.model_id: KIMI_K3,
        }
        self.config = SimpleNamespace(
            default_model=KIMI_K3.model_id,
            direct_chat_memory_recall=False,
            direct_chat_history_enabled=False,
            direct_chat_history_max_turns=20,
        )
        self.provider_mesh = SimpleNamespace(
            _last_usage={"prompt_tokens": 10, "completion_tokens": 10},
            _last_cost=0.0,
            _last_successful_model=DEEPSEEK_V4_FLASH.model_id,
        )
        self.calls: list[dict] = []

    def list_models(self) -> list[str]:
        return list(self.registry)

    async def query_stream(self, prompt: str, *, model_id=None, **kwargs):
        self.calls.append({"prompt": prompt, "model_id": model_id})
        yield "answer chunk"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Keep Clerk/trial env isolated from the developer .env."""
    for name in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY",
                 "CLERK_REQUIRE_SIGNIN", "TRIAL_LIMITS_ENABLED",
                 "TRIAL_MAX_QUERIES", "TRIAL_MAX_CREDITS",
                 "TRIAL_WINDOW_HOURS"):
        monkeypatch.delenv(name, raising=False)
    # Deterministic guest allowlist (the developer .env may override it).
    monkeypatch.setenv("GUEST_MODELS", "deepseek-v4-flash,glm-5.2")
    auth_clerk.reset_cache()
    yield
    auth_clerk.reset_cache()


def _make_app(tmp_path, monkeypatch, *, trial_enabled: bool = True,
              claims=None):
    """A real Flask app: API_TOKEN guard, stub harness, throwaway stores."""
    monkeypatch.setenv("API_TOKEN", TOKEN)
    if trial_enabled:
        monkeypatch.setenv("TRIAL_LIMITS_ENABLED", "true")
    if claims is None:
        claims = {"sub": CLERK_SUB}
    monkeypatch.setattr(
        auth_clerk, "verify_token_claims",
        lambda token: dict(claims) if token == CLERK_JWT else None)
    app = Flask("test_trial_limits")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    app.config["DATA_DIR_PATH"] = tmp_path / "data"
    clients_store.set_db_path(tmp_path / "data")
    web_guests.set_db_path(tmp_path / "data")
    harness = StubTrialHarness()
    monkeypatch.setattr(routes_query, "get_harness", lambda: harness)
    web_auth.init_auth(app)
    register_routes(app)
    app.test_trial_harness = harness
    return app


@pytest.fixture
def app(tmp_path, monkeypatch):
    yield _make_app(tmp_path, monkeypatch)
    clients_store.set_db_path(None)
    web_guests.set_db_path(None)


def _clerk_headers():
    return {"Authorization": f"Bearer {CLERK_JWT}"}


def _post_query(app, model=None):
    body = {"prompt": "hello"}
    if model:
        body["model"] = model
    resp = app.test_client().post(
        "/api/query", json=body, headers=_clerk_headers())
    return resp


class TestTrialFlagOff:
    def test_uncapped_when_disabled(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path, monkeypatch, trial_enabled=False)
        try:
            for _ in range(7):
                resp = _post_query(app)
                assert resp.status_code == 200
                resp.get_data()  # drain the stream
            # No trial row is even created.
            assert clients_store.trial_record(CLERK_SUB)["queries_used"] == 0
        finally:
            clients_store.set_db_path(None)
            web_guests.set_db_path(None)

    def test_non_trial_model_allowed_when_disabled(
            self, tmp_path, monkeypatch):
        app = _make_app(tmp_path, monkeypatch, trial_enabled=False)
        try:
            resp = _post_query(app, model=KIMI_K3.model_id)
            assert resp.status_code == 200
            resp.get_data()
        finally:
            clients_store.set_db_path(None)
            web_guests.set_db_path(None)


class TestTrialEnforcement:
    def test_first_five_queries_pass_sixth_429(self, app):
        for i in range(5):
            resp = _post_query(app)
            assert resp.status_code == 200, f"query {i + 1} should pass"
            resp.get_data()
        resp = _post_query(app)
        assert resp.status_code == 429
        body = resp.get_json()
        assert body["data"] == "quota_exceeded"
        assert body["usage"]["queries_used"] == 5
        assert body["usage"]["max_queries"] == 5

    def test_credit_cap_trips_429(self, app, monkeypatch):
        monkeypatch.setenv("TRIAL_MAX_CREDITS", "15")
        app.test_trial_harness.provider_mesh._last_cost = 0.10  # 10 credits
        resp = _post_query(app)
        assert resp.status_code == 200
        resp.get_data()  # first run records 10 credits
        resp = _post_query(app)
        assert resp.status_code == 200
        resp.get_data()  # 20 credits total — over the 15 cap
        resp = _post_query(app)
        assert resp.status_code == 429
        assert resp.get_json()["data"] == "quota_exceeded"

    def test_window_expiry_trips_429(self, app, monkeypatch):
        resp = _post_query(app)
        assert resp.status_code == 200
        resp.get_data()
        # Push started_at 49 hours into the past.
        past = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 49 * 3600))
        with clients_store._connect() as db:
            db.execute(
                "UPDATE trial_usage SET started_at = ? WHERE clerk_user_id = ?",
                (past, CLERK_SUB))
        resp = _post_query(app)
        assert resp.status_code == 429
        assert resp.get_json()["data"] == "quota_exceeded"

    def test_non_flash_model_rejected_400(self, app):
        resp = _post_query(app, model=KIMI_K3.model_id)
        assert resp.status_code == 400
        assert "DeepSeek V4 Flash" in resp.get_json()["data"]

    def test_default_model_is_flash(self, app):
        resp = _post_query(app)
        assert resp.status_code == 200
        resp.get_data()
        assert app.test_trial_harness.calls[0]["model_id"] == \
            DEEPSEEK_V4_FLASH.model_id

    def test_trial_credits_recorded_at_stream_done(self, app):
        app.test_trial_harness.provider_mesh._last_cost = 0.10
        resp = _post_query(app)
        resp.get_data()
        status = clients_store.trial_status(CLERK_SUB)
        assert status["queries_used"] == 1
        assert status["credits_used"] == 10  # $0.10 → 10 credits

    def test_auth_me_reports_trial(self, app):
        resp = app.test_client().get("/api/auth/me", headers=_clerk_headers())
        assert resp.status_code == 200
        trial = resp.get_json()["trial"]
        assert trial["max_queries"] == 5
        assert trial["max_credits"] == 30
        assert trial["within_limits"] is True


class TestUncappedCallers:
    def test_active_subscriber_uncapped(self, app):
        clients_store.upsert_from_subscription(
            stripe_customer_id="cus_trial_sub",
            clerk_user_id=CLERK_SUB, status="active")
        # Subscribers bypass the TRIAL caps; the subscriber shared-model
        # gate (plan pricing 2026-08-16) allows Flash on the default basic
        # tier within the dollar budget.
        for _ in range(7):
            resp = _post_query(app, model=DEEPSEEK_V4_FLASH.model_id)
            assert resp.status_code == 200
            resp.get_data()

    def test_active_subscriber_gated_on_non_shared_model(self, app):
        clients_store.upsert_from_subscription(
            stripe_customer_id="cus_trial_sub",
            clerk_user_id=CLERK_SUB, status="active")
        # A non-shared model without the user's own key is refused with
        # the BYOK/upgrade hint (new subscriber gate).
        resp = _post_query(app, model=KIMI_K3.model_id)
        assert resp.status_code == 402
        assert "not included" in resp.get_json()["data"]

    def test_trialing_subscriber_uncapped(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path, monkeypatch,
                        claims={"sub": "user_trialing_sub"})
        try:
            clients_store.upsert_from_subscription(
                stripe_customer_id="cus_trialing",
                clerk_user_id="user_trialing_sub", status="trialing")
            for _ in range(7):
                resp = _post_query(app, model=DEEPSEEK_V4_FLASH.model_id)
                assert resp.status_code == 200
                resp.get_data()
        finally:
            clients_store.set_db_path(None)
            web_guests.set_db_path(None)

    def test_api_token_not_mistaken_for_trial(self, app):
        for _ in range(7):
            resp = app.test_client().post(
                "/api/query", json={"prompt": "hi", "model": KIMI_K3.model_id},
                headers={"Authorization": f"Bearer {TOKEN}"})
            assert resp.status_code == 200
            resp.get_data()
        # API_TOKEN path reports no trial block.
        resp = app.test_client().get(
            "/api/auth/me", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.get_json()["trial"] is None

    def test_canceled_subscription_is_capped(self, app):
        clients_store.upsert_from_subscription(
            stripe_customer_id="cus_canceled",
            clerk_user_id=CLERK_SUB, status="canceled")
        for _ in range(5):
            resp = _post_query(app)
            assert resp.status_code == 200
            resp.get_data()
        assert _post_query(app).status_code == 429

    def test_guest_path_unchanged(self, app):
        record = web_guests.create(max_queries=10, max_tokens=100000)
        resp = app.test_client().post(
            "/api/query", json={"prompt": "hi",
                                "model": DEEPSEEK_V4_FLASH.model_id},
            headers={"Authorization": f"Bearer {record['token']}"})
        assert resp.status_code == 200
        resp.get_data()
        updated = web_guests.lookup(record["token"])
        assert updated["queries_used"] == 1
        # Guest usage goes to the guests store, not the trial store.
        with clients_store._connect() as db:
            row = db.execute(
                "SELECT * FROM trial_usage WHERE clerk_user_id = ?",
                (CLERK_SUB,)).fetchone()
        assert row is None
