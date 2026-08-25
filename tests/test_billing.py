"""
Offline tests for the Stripe billing spine (routes_billing.py + clients.py).

Covers:
- POST /api/billing/checkout: 503 when unconfigured; correct Session
  payload and returned URL when configured (requests.post monkeypatched).
- POST /api/billing/webhook: 400 on bad/missing signature; a correctly
  signed checkout.session.completed upserts a client row (tmp DATA_DIR);
  customer.subscription.deleted marks the client canceled.
- Auth: the webhook is reachable WITHOUT any credential even when
  API_TOKEN / CLERK_REQUIRE_SIGNIN lock the app (its own signature check
  is the auth), while /api/billing/clients stays guarded.

Everything runs offline: every requests call to api.stripe.com is
monkeypatched.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time

import pytest
import requests
from flask import Flask, g

# Make the project root importable (same pattern as test_api_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import auth_clerk
from model_harness.web import clients as clients_store
from model_harness.web import pay_hub
from model_harness.web import routes_billing
from model_harness.web.routes import register_routes

TOKEN = "test-token-abc123"
WHSEC = "whsec_testsecret"
SK = "sk_test_123"
PRICE = "price_123"


# ──────────────────────────────────────────────────────────────────────
# Fixtures / helpers
# ──────────────────────────────────────────────────────────────────────

def _make_app(tmp_path):
    """A real Flask app with the real routes, but throwaway storage."""
    app = Flask("test_billing")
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
def _clean_env(monkeypatch):
    """Isolate Stripe/Clerk env from the developer .env and other tests."""
    for name in ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET",
                 "STRIPE_PRICE_ID", "STRIPE_SUCCESS_URL", "STRIPE_CANCEL_URL",
                 "CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    auth_clerk.reset_cache()
    yield
    auth_clerk.reset_cache()


@pytest.fixture
def app_locked(monkeypatch, tmp_path):
    """App with API_TOKEN set — all /api/* routes guarded (except webhook)."""
    monkeypatch.setenv("API_TOKEN", TOKEN)
    return _make_app(tmp_path)


@pytest.fixture
def stripe_on(monkeypatch):
    """Billing configured; all Stripe HTTP calls must be monkeypatched."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", SK)
    monkeypatch.setenv("STRIPE_PRICE_ID", PRICE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WHSEC)


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _sign(payload: bytes, secret: str = WHSEC, ts: int | None = None) -> str:
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(),
                   str(ts).encode() + b"." + payload,
                   hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _event(event_type: str, obj: dict) -> bytes:
    return json.dumps({
        "id": "evt_1",
        "type": event_type,
        "data": {"object": obj},
    }).encode()


CHECKOUT_SESSION = {
    "id": "cs_test_1",
    "mode": "subscription",
    "status": "complete",
    "customer": "cus_1",
    "subscription": "sub_1",
    "customer_email": "ada@example.com",
    "metadata": {"clerk_user_id": "user_1", "subdomain": "ada"},
}


def test_billing_return_page(monkeypatch, tmp_path):
    """GET /billing/return renders the post-checkout landing page."""
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    app = _make_app(tmp_path)
    resp = app.test_client().get("/billing/return")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "activating" in html
    assert "Manage plan" in html
    assert "pay.kucatoo.ai" in html


def test_manage_plan_requires_clerk_email(tmp_path):
    app = _make_app(tmp_path)
    with app.test_request_context("/api/billing/manage"):
        g.clerk_user_id = None
        g.clerk_email = None
        resp = app.view_functions["billing.manage_plan"]()
        assert resp[1] == 401


def test_manage_plan_503_when_hub_unconfigured(tmp_path, monkeypatch):
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    monkeypatch.delenv("PAY_HUB_API_KEY", raising=False)
    app = _make_app(tmp_path)
    with app.test_request_context("/api/billing/manage"):
        g.clerk_user_id = "user_1"
        g.clerk_email = "ada@example.com"
        resp = app.view_functions["billing.manage_plan"]()
        assert resp[1] == 503


def test_manage_plan_returns_portal_url(tmp_path, monkeypatch):
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    monkeypatch.setenv("PAY_HUB_API_KEY", "sk_product_coder")
    monkeypatch.setattr(
        pay_hub, "portal_url",
        lambda email, return_url: "https://billing.stripe.com/p/session_1")
    app = _make_app(tmp_path)
    with app.test_request_context("/api/billing/manage"):
        g.clerk_user_id = "user_1"
        g.clerk_email = "ada@example.com"
        resp = app.view_functions["billing.manage_plan"]()
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["portal_url"] == "https://billing.stripe.com/p/session_1"


def test_manage_plan_return_url_is_https_remote(tmp_path, monkeypatch):
    """The Stripe return_url must be https even though Fly forwards plain
    HTTP without X-Forwarded-Proto (regression: the hub rejected an http://
    return_url, surfacing as a 502 on /api/billing/manage)."""
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    monkeypatch.setenv("PAY_HUB_API_KEY", "sk_product_coder")
    monkeypatch.setenv("KUCATOO_REMOTE", "1")
    monkeypatch.setenv("ENVIRONMENT", "production")
    captured = {}

    def fake_portal(email, return_url):
        captured["return_url"] = return_url
        return "https://billing.stripe.com/p/session_1"

    monkeypatch.setattr(pay_hub, "portal_url", fake_portal)
    app = _make_app(tmp_path)
    with app.test_request_context(
            "/api/billing/manage",
            base_url="http://kucatoo-code.fly.dev/api/billing/manage"):
        g.clerk_user_id = "user_1"
        g.clerk_email = "ada@example.com"
        resp = app.view_functions["billing.manage_plan"]()
        assert resp.status_code == 200
    assert captured["return_url"] == "https://kucatoo-code.fly.dev/billing/return"


def test_manage_plan_return_url_is_http_local(tmp_path, monkeypatch):
    """Local dev keeps http:// (no KUCATOO_REMOTE / production flags)."""
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    monkeypatch.setenv("PAY_HUB_API_KEY", "sk_product_coder")
    monkeypatch.delenv("KUCATOO_REMOTE", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    captured = {}

    def fake_portal(email, return_url):
        captured["return_url"] = return_url
        return "https://billing.stripe.com/p/session_1"

    monkeypatch.setattr(pay_hub, "portal_url", fake_portal)
    app = _make_app(tmp_path)
    with app.test_request_context(
            "/api/billing/manage",
            base_url="http://localhost:5000/api/billing/manage"):
        g.clerk_user_id = "user_1"
        g.clerk_email = "ada@example.com"
        resp = app.view_functions["billing.manage_plan"]()
        assert resp.status_code == 200
    assert captured["return_url"] == "http://localhost:5000/billing/return"


def test_change_plan_requires_clerk(tmp_path):
    app = _make_app(tmp_path)
    with app.test_request_context("/api/billing/change", method="POST",
                                  data=json.dumps({"plan": "plus_monthly"}),
                                  content_type="application/json"):
        g.clerk_user_id = None
        g.clerk_email = None
        resp = app.view_functions["billing.change_plan"]()
        assert resp[1] == 401


def test_change_plan_calls_hub(tmp_path, monkeypatch):
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    monkeypatch.setenv("PAY_HUB_API_KEY", "sk_product_coder")
    calls = []
    monkeypatch.setattr(
        pay_hub, "change_plan",
        lambda email, plan, bandwidth=None, storage_gb=None:
            calls.append((email, plan, bandwidth, storage_gb)) or (True, ""))
    app = _make_app(tmp_path)
    with app.test_request_context(
            "/api/billing/change", method="POST",
            data=json.dumps({"plan": "plus_monthly", "bandwidth": "large",
                             "storage_gb": 2}),
            content_type="application/json"):
        g.clerk_user_id = "user_1"
        g.clerk_email = "ada@example.com"
        resp = app.view_functions["billing.change_plan"]()
        assert resp.status_code == 200
        assert calls == [("ada@example.com", "plus_monthly", "large", 2)]


# ──────────────────────────────────────────────────────────────────────
# Checkout
# ──────────────────────────────────────────────────────────────────────

class TestCheckout:
    def test_unconfigured_returns_503(self, app_locked):
        resp = app_locked.test_client().post(
            "/api/billing/checkout",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 503
        body = resp.get_json()
        assert body["ok"] is False
        assert body["error"] == "billing_not_configured"

    def test_checkout_requires_auth(self, app_locked, stripe_on):
        resp = app_locked.test_client().post("/api/billing/checkout")
        assert resp.status_code == 401

    def test_session_payload_and_url(self, app_locked, stripe_on, monkeypatch):
        calls = []

        def fake_post(url, data=None, auth=None, timeout=None):
            calls.append((url, data, auth))
            return _Resp({"id": "cs_test_9",
                          "url": "https://checkout.stripe.com/pay/cs_test_9"})

        monkeypatch.setattr(requests, "post", fake_post)
        resp = app_locked.test_client().post(
            "/api/billing/checkout",
            json={"email": "ada@example.com",
                  "clerk_user_id": "user_1",
                  "subdomain": "ada"},
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert body["url"] == "https://checkout.stripe.com/pay/cs_test_9"

        url, data, auth = calls[0]
        assert url == "https://api.stripe.com/v1/checkout/sessions"
        assert auth == (SK, "")
        assert data["mode"] == "subscription"
        assert data["line_items[0][price]"] == PRICE
        assert data["line_items[0][quantity]"] == "1"
        assert data["customer_email"] == "ada@example.com"
        assert data["metadata[clerk_user_id]"] == "user_1"
        assert data["metadata[subdomain]"] == "ada"
        # Session id placeholder appended to the default success URL.
        assert "{CHECKOUT_SESSION_ID}" in data["success_url"]
        assert data["cancel_url"]

    def test_stripe_error_returns_502(self, app_locked, stripe_on, monkeypatch):
        def boom(url, data=None, auth=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "post", boom)
        resp = app_locked.test_client().post(
            "/api/billing/checkout",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 502
        assert resp.get_json()["error"] == "stripe_error"


# ──────────────────────────────────────────────────────────────────────
# Webhook signature verification
# ──────────────────────────────────────────────────────────────────────

class TestWebhookSignature:
    def test_missing_signature_rejected(self, app_locked, stripe_on):
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        resp = app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json")
        assert resp.status_code == 400

    def test_wrong_signature_rejected(self, app_locked, stripe_on):
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        resp = app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json",
            headers={"Stripe-Signature": _sign(payload, secret="whsec_wrong")})
        assert resp.status_code == 400

    def test_stale_timestamp_rejected(self, app_locked, stripe_on):
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        old = int(time.time()) - 600
        resp = app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json",
            headers={"Stripe-Signature": _sign(payload, ts=old)})
        assert resp.status_code == 400

    def test_unconfigured_webhook_returns_503(self, app_locked, monkeypatch):
        monkeypatch.setenv("STRIPE_SECRET_KEY", SK)  # key but no whsec
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        resp = app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json",
            headers={"Stripe-Signature": _sign(payload)})
        assert resp.status_code == 503


# ──────────────────────────────────────────────────────────────────────
# Webhook event handling
# ──────────────────────────────────────────────────────────────────────

class TestWebhookEvents:
    def _post(self, app, event_type: str, obj: dict):
        payload = _event(event_type, obj)
        return app.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json",
            headers={"Stripe-Signature": _sign(payload)})

    def test_checkout_completed_upserts_client(
            self, app_locked, stripe_on, monkeypatch):
        def fake_get(url, auth=None, timeout=None):
            assert url.endswith("/subscriptions/sub_1")
            return _Resp({
                "id": "sub_1",
                "status": "trialing",
                "items": {"data": [{"price": {"id": PRICE}}]},
            })

        monkeypatch.setattr(requests, "get", fake_get)
        resp = self._post(app_locked, "checkout.session.completed",
                          CHECKOUT_SESSION)
        assert resp.status_code == 200
        assert resp.get_json() == {"received": True}

        client = clients_store.get_client("cus_1")
        assert client is not None
        assert client["email"] == "ada@example.com"
        assert client["clerk_user_id"] == "user_1"
        assert client["subdomain"] == "ada"
        assert client["stripe_subscription_id"] == "sub_1"
        assert client["price_id"] == PRICE
        assert client["status"] == "trialing"

    def test_checkout_completed_fails_open_when_api_down(
            self, app_locked, stripe_on, monkeypatch):
        def boom(url, auth=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "get", boom)
        resp = self._post(app_locked, "checkout.session.completed",
                          CHECKOUT_SESSION)
        assert resp.status_code == 200
        client = clients_store.get_client("cus_1")
        assert client is not None
        assert client["status"] == "complete"  # status from the session

    def test_subscription_deleted_marks_canceled(
            self, app_locked, stripe_on, monkeypatch):
        def boom(url, auth=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "get", boom)
        self._post(app_locked, "checkout.session.completed", CHECKOUT_SESSION)
        resp = self._post(app_locked, "customer.subscription.deleted",
                          {"id": "sub_1", "customer": "cus_1"})
        assert resp.status_code == 200
        assert clients_store.get_client("cus_1")["status"] == "canceled"

    def test_subscription_updated_sets_status(
            self, app_locked, stripe_on, monkeypatch):
        def boom(url, auth=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "get", boom)
        self._post(app_locked, "checkout.session.completed", CHECKOUT_SESSION)
        resp = self._post(app_locked, "customer.subscription.updated",
                          {"id": "sub_1", "customer": "cus_1",
                           "status": "past_due"})
        assert resp.status_code == 200
        assert clients_store.get_client("cus_1")["status"] == "past_due"

    def test_unknown_event_type_ignored(self, app_locked, stripe_on):
        resp = self._post(app_locked, "invoice.paid", {"customer": "cus_x"})
        assert resp.status_code == 200
        assert resp.get_json() == {"received": True}


# ──────────────────────────────────────────────────────────────────────
# Auth: webhook exempt, the rest guarded
# ──────────────────────────────────────────────────────────────────────

class TestWebhookAuthExemption:
    def test_webhook_reachable_without_credentials_api_token(
            self, app_locked, stripe_on):
        """With API_TOKEN locking /api/*, the webhook still reaches its own
        signature check (400 bad sig — NOT 401 from the guard)."""
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        resp = app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json")
        assert resp.status_code == 400

    def test_webhook_reachable_without_credentials_require_signin(
            self, monkeypatch, tmp_path, stripe_on):
        """Same with Clerk authoritative (CLERK_REQUIRE_SIGNIN=true)."""
        monkeypatch.delenv("API_TOKEN", raising=False)
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_Zm9vLmV4YW1wbGUuY29tJA")
        monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "true")
        app = _make_app(tmp_path)
        # Sanity: the guard really is on.
        assert app.test_client().get("/api/billing/clients").status_code == 401
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        resp = app.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json")
        assert resp.status_code == 400  # handler reached, sig rejected

    def test_clients_endpoint_requires_auth(self, app_locked, stripe_on):
        assert app_locked.test_client().get(
            "/api/billing/clients").status_code == 401

    def test_clients_endpoint_lists_clients(
            self, app_locked, stripe_on, monkeypatch):
        def boom(url, auth=None, timeout=None):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "get", boom)
        payload = _event("checkout.session.completed", CHECKOUT_SESSION)
        app_locked.test_client().post(
            "/api/billing/webhook", data=payload,
            content_type="application/json",
            headers={"Stripe-Signature": _sign(payload)})
        resp = app_locked.test_client().get(
            "/api/billing/clients",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert [c["stripe_customer_id"] for c in body["clients"]] == ["cus_1"]
