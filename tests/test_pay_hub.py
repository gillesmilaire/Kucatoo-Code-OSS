"""
Offline tests for the Kucatoo-Pay hub client
(``model_harness/web/pay_hub.py``, hosting plan §7).

No network: ``requests.post`` is monkeypatched. Covers configuration
gating, the entitlement round-trip, the in-process cache and the
fail-open ``None`` on hub errors (the deploy gate falls back to the
embedded clients.db check when this happens).
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import pay_hub


class _Resp:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self.text = text
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("PAY_HUB_URL", "PAY_HUB_API_KEY", "PAY_HUB_PRODUCT"):
        monkeypatch.delenv(name, raising=False)
    pay_hub._CACHE.clear()


def _configure(monkeypatch):
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    monkeypatch.setenv("PAY_HUB_API_KEY", "sk_product_coder")


def test_configured_requires_url_and_key(monkeypatch):
    assert pay_hub.configured() is False
    monkeypatch.setenv("PAY_HUB_URL", "https://pay.kucatoo.ai")
    assert pay_hub.configured() is False  # key still missing
    _configure(monkeypatch)
    assert pay_hub.configured() is True
    assert pay_hub.product() == "coder"


def test_entitlement_round_trip(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_post(url, json=None, headers=None, timeout=10):
        calls.append((url, json, headers))
        return _Resp(200, {"entitled": True, "status": "active",
                           "plan": "coder_monthly", "customer_id": "cus_1"})

    monkeypatch.setattr(pay_hub.requests, "post", fake_post)
    ok, payload = pay_hub.entitled("ada@example.com")
    assert ok is True
    assert payload["status"] == "active"
    assert calls[0][0] == "https://pay.kucatoo.ai/v1/entitlements"
    assert calls[0][1] == {"customer_email": "ada@example.com",
                           "product": "coder"}
    assert calls[0][2]["Authorization"] == "Bearer sk_product_coder"


def test_not_entitled_is_a_no_not_unknown(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        pay_hub.requests, "post",
        lambda url, json=None, headers=None, timeout=10:
        _Resp(200, {"entitled": False, "status": "canceled"}))
    ok, payload = pay_hub.entitled("ada@example.com")
    assert ok is False
    assert payload is not None  # the hub answered — caller refuses


def test_entitlement_caches_for_ttl(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_post(url, json=None, headers=None, timeout=10):
        calls.append(1)
        return _Resp(200, {"entitled": True, "status": "active"})

    monkeypatch.setattr(pay_hub.requests, "post", fake_post)
    pay_hub.entitled("ada@example.com")
    pay_hub.entitled("ada@example.com")
    assert len(calls) == 1  # second call served from the cache


def test_hub_error_fails_open_to_none(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        pay_hub.requests, "post",
        lambda url, json=None, headers=None, timeout=10:
        _Resp(500, None, "boom"))
    ok, payload = pay_hub.entitled("ada@example.com")
    assert ok is False
    assert payload is None  # "unknown", not "not entitled" — caller falls back


def test_unconfigured_returns_none(monkeypatch):
    ok, payload = pay_hub.entitled("ada@example.com")
    assert ok is False
    assert payload is None


def test_portal_url_round_trip(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_post(url, json=None, headers=None, timeout=10):
        calls.append((url, json, headers))
        return _Resp(200, {"portal_url": "https://billing.stripe.com/p/session_1"})

    monkeypatch.setattr(pay_hub.requests, "post", fake_post)
    url = pay_hub.portal_url("ada@example.com", "https://coder.kucatoo.ai/billing/return")
    assert url == "https://billing.stripe.com/p/session_1"
    assert calls[0][0] == "https://pay.kucatoo.ai/api/portal"
    assert calls[0][1] == {"email": "ada@example.com", "product": "coder",
                           "return_url": "https://coder.kucatoo.ai/billing/return"}
    assert calls[0][2]["Authorization"] == "Bearer sk_product_coder"


def test_portal_url_fails_open_to_none(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        pay_hub.requests, "post",
        lambda url, json=None, headers=None, timeout=10: _Resp(500, None, "boom"))
    assert pay_hub.portal_url("ada@example.com", "https://x/") is None


def test_portal_url_unconfigured_is_none(monkeypatch):
    assert pay_hub.portal_url("ada@example.com", "https://x/") is None


def test_change_plan_round_trip(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_post(url, json=None, headers=None, timeout=10):
        calls.append((url, json, headers))
        return _Resp(200, {"ok": True, "subscription_id": "sub_1"})

    monkeypatch.setattr(pay_hub.requests, "post", fake_post)
    ok, message = pay_hub.change_plan("ada@example.com", "plus_monthly",
                                      bandwidth="large", storage_gb=2)
    assert ok is True and message == ""
    assert calls[0][0] == "https://pay.kucatoo.ai/api/subscription/change"
    assert calls[0][1] == {"email": "ada@example.com", "product": "coder",
                           "price": "plus_monthly", "bandwidth": "large",
                           "storage_gb": 2}
    assert calls[0][2]["Authorization"] == "Bearer sk_product_coder"


def test_change_plan_reports_hub_error(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        pay_hub.requests, "post",
        lambda url, json=None, headers=None, timeout=10:
        _Resp(422, {"detail": "Unknown bandwidth tier 'xl'"}))
    ok, message = pay_hub.change_plan("ada@example.com", "plus_monthly",
                                      bandwidth="xl")
    assert ok is False
    assert "Unknown bandwidth tier" in message
