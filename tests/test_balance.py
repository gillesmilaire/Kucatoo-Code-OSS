"""
Provider balance reporting (model_harness.core.balance) + the
GET /api/loop/balance route. Offline: the HTTP transport is injected as a
fake; no real provider is contacted.
"""

from __future__ import annotations

import time
import types

import pytest
from flask import Flask

from model_harness.core import balance
from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes


def _fake_transport(responses):
    """url -> (status, payload). Returns (fetch_fn, calls)."""
    calls = []

    def fetch(url, api_key):
        calls.append(url)
        status, payload = responses.get(url, (404, None))
        return status, payload, None

    return fetch, calls


@pytest.fixture(autouse=True)
def _fresh_cache():
    balance.clear_cache()
    yield
    balance.clear_cache()


def test_deepseek_official_cny(monkeypatch):
    monkeypatch.setattr(balance, "CNY_PER_USD", 7.2)
    fetch, _ = _fake_transport({
        "https://api.deepseek.com/user/balance": (200, {
            "is_available": True,
            "balance_infos": [{"currency": "CNY", "total_balance": "36.00",
                               "granted_balance": "6.00",
                               "topped_up_balance": "30.00"}]}),
    })
    out = balance.fetch_provider_balances({"deepseek": "k"}, fetch_fn=fetch)
    e = out["deepseek"]
    assert e["ok"] and e["source"] == "official"
    assert e["balance"] == 36.0 and e["currency"] == "CNY"
    assert e["usd_estimate"] == round(36.0 / 7.2, 2)
    assert e["cached"] is False and e["fetched_at"]


def test_kimi_falls_back_to_cn_endpoint():
    fetch, calls = _fake_transport({
        "https://api.moonshot.ai/v1/users/me/balance": (401, None),
        "https://api.moonshot.cn/v1/users/me/balance": (
            200, {"available_balance": "5.25"}),
    })
    out = balance.fetch_provider_balances({"kimi": "k"}, fetch_fn=fetch)
    e = out["kimi"]
    assert e["ok"]
    assert e["balance"] == 5.25
    assert len(calls) == 2  # tried the intl endpoint first
    assert e["endpoint"].endswith("moonshot.cn/v1/users/me/balance")


def test_openrouter_credits_subtracts_usage():
    fetch, _ = _fake_transport({
        "https://openrouter.ai/api/v1/credits": (200, {
            "data": {"total_credits": "10.00", "total_usage": "2.50"}}),
    })
    out = balance.fetch_provider_balances(
        {"openrouter": "k"}, fetch_fn=fetch)
    e = out["openrouter"]
    assert e["ok"] and e["balance"] == 7.5 and e["currency"] == "USD"
    assert e["usd_estimate"] == 7.5


def test_glm_undocumented_raw_passthrough():
    fetch, _ = _fake_transport({
        "https://api.z.ai/api/monitor/usage/quota/limit": (
            200, {"quota_limit": 100, "quota_used": 25, "remain": 75}),
    })
    out = balance.fetch_provider_balances({"glm": "k"}, fetch_fn=fetch)
    e = out["glm"]
    assert e["ok"] and e["source"] == "undocumented"
    assert e["balance"] == 100  # first quota-shaped numeric field
    assert "raw" in e  # schema unknown — raw payload rides along


def test_unsupported_providers_explain_why():
    fetch, calls = _fake_transport({})
    out = balance.fetch_provider_balances(
        {"qwen": "k", "minimax": "k"}, fetch_fn=fetch)
    assert out["qwen"]["ok"] is False
    assert "no public balance API" in out["qwen"]["error"]
    assert out["minimax"]["ok"] is False
    assert calls == []  # never touches the network


def test_cache_ttl_and_refresh():
    fetch, calls = _fake_transport({
        "https://api.deepseek.com/user/balance": (200, {
            "balance_infos": [{"currency": "CNY", "total_balance": "10"}]}),
    })
    a = balance.fetch_provider_balances({"deepseek": "k"}, fetch_fn=fetch)
    assert a["deepseek"]["cached"] is False
    b = balance.fetch_provider_balances({"deepseek": "k"}, fetch_fn=fetch)
    assert b["deepseek"]["cached"] is True
    assert len(calls) == 1
    c = balance.fetch_provider_balances(
        {"deepseek": "k"}, fetch_fn=fetch, refresh=True)
    assert c["deepseek"]["cached"] is False
    assert len(calls) == 2
    # an expired TTL refetches on the next call
    with balance._LOCK:
        balance._CACHE["deepseek"]["_fetched_ts"] = time.time() - 10**6
    d = balance.fetch_provider_balances({"deepseek": "k"}, fetch_fn=fetch)
    assert d["deepseek"]["cached"] is False


def test_all_fail_returns_ok_false_never_raises():
    fetch, _ = _fake_transport({})  # every candidate 404s
    out = balance.fetch_provider_balances(
        {"deepseek": "k", "kimi": "k"}, fetch_fn=fetch)
    for e in out.values():
        assert e["ok"] is False and e["error"]


# ── route ──────────────────────────────────────────────────────────────

def test_loop_balance_route(monkeypatch, tmp_path):
    monkeypatch.setattr(
        routes_scheduler, "get_harness",
        lambda: types.SimpleNamespace(registry={"m": object()}))
    monkeypatch.setattr(
        balance, "providers_with_keys", lambda reg: {"deepseek": "k"})
    monkeypatch.setattr(
        balance, "fetch_provider_balances",
        lambda keys, refresh=False: {"deepseek": {
            "ok": True, "source": "official", "balance": 36.0,
            "currency": "CNY", "usd_estimate": 5.0,
            "cached": not refresh, "fetched_at": "2026-08-14T12:00:00"}})
    app = Flask("test_balance")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {"data_dir": tmp_path}
    register_routes(app)
    body = app.test_client().get("/api/loop/balance").get_json()
    assert body["ok"]
    assert body["providers"]["deepseek"]["usd_estimate"] == 5.0
