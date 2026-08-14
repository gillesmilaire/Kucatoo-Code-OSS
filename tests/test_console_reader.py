"""
Console reader (model_harness.core.console_reader) + its merge into
GET /api/loop/balance. Offline: Playwright pages are faked; no browser is
launched by the suite.
"""

from __future__ import annotations

import time
import types

import pytest
from flask import Flask

from model_harness.core import balance, console_reader
from model_harness.web import routes_scheduler
from model_harness.web.routes import register_routes


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    console_reader.clear_cache()
    yield
    console_reader.clear_cache()


class _FakeEl:
    def __init__(self, text):
        self._text = text

    def inner_text(self):
        return self._text


class _FakePage:
    def __init__(self, text, elements=None):
        self._text = text
        self._elements = elements or {}

    def goto(self, url, timeout=None, wait_until=None):
        pass

    def wait_for_load_state(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        pass

    def inner_text(self, sel):
        return self._text

    def query_selector(self, sel):
        return self._elements.get(sel)

    def close(self):
        pass


# ── amount extraction ─────────────────────────────────────────────────

def test_extract_amount_keyword_first():
    amt, cur = console_reader._extract_amount_near(
        "Subscription overview\nRemaining quota: 1,234 tokens",
        ["quota", "remaining"])
    assert amt == 1234.0 and cur is None


def test_extract_amount_number_first_with_currency():
    amt, cur = console_reader._extract_amount_near(
        "You have $12.30 remaining this month", ["remaining"])
    assert amt == 12.3 and cur == "USD"


def test_extract_amount_cny_marker():
    amt, cur = console_reader._extract_amount_near(
        "当前余额 ¥88.50 可用", ["余额"])
    assert amt == 88.5 and cur == "CNY"


def test_extract_amount_no_match():
    assert console_reader._extract_amount_near("nothing here", ["quota"]) \
        == (None, None)


# ── _read_page against fake pages (sleeps patched out) ────────────────

def test_read_page_detects_login_wall(monkeypatch):
    monkeypatch.setattr(console_reader.time, "sleep", lambda s: None)
    page = _FakePage("Welcome — please Sign in to continue")
    entry = console_reader._read_page("glm", page)
    assert entry["ok"] is False
    assert entry["needs_login"] is True
    assert "sign-in" in entry["error"]


def test_read_page_extracts_via_fallback_text(monkeypatch):
    monkeypatch.setattr(console_reader.time, "sleep", lambda s: None)
    page = _FakePage("Model Studio\nRemaining quota 1,234 of 5,000")
    entry = console_reader._read_page("qwen", page)
    assert entry["ok"] is True
    assert entry["balance"] == 1234.0
    assert entry["source"] == "browser"


def test_read_page_extracts_via_selector_and_converts(monkeypatch):
    monkeypatch.setattr(console_reader.time, "sleep", lambda s: None)
    monkeypatch.setattr(balance, "CNY_PER_USD", 7.2)
    page = _FakePage("dashboard", elements={
        '[class*="balance"]': _FakeEl("Account balance: ¥88.50")})
    entry = console_reader._read_page("minimax", page)
    assert entry["ok"] is True
    assert entry["balance"] == 88.5
    assert entry["currency"] == "CNY"
    assert entry["usd_estimate"] == round(88.5 / 7.2, 2)


def test_read_page_no_figure_keeps_raw(monkeypatch):
    monkeypatch.setattr(console_reader.time, "sleep", lambda s: None)
    page = _FakePage("a console page with no numbers at all")
    entry = console_reader._read_page("glm", page)
    assert entry["ok"] is False
    assert "no balance figure" in entry["error"]
    assert "raw" in entry


# ── cache + background reads ───────────────────────────────────────────

def test_cached_entries_ttl_and_flag():
    entry = console_reader._entry("glm", True, balance=5.0)
    console_reader._store("glm", entry)
    cached = console_reader.cached_entries(["glm"])["glm"]
    assert cached is not None and cached["cached"] is True
    assert cached["balance"] == 5.0
    assert console_reader.cached_entries(["glm"], ttl=0)["glm"] is None
    assert console_reader.cached_entries(["minimax"])["minimax"] is None


def test_refresh_stale_force_and_dedupe(monkeypatch):
    calls = []
    monkeypatch.setattr(console_reader, "read_providers",
                        lambda ps: calls.append(list(ps)) or {})
    assert console_reader.refresh_stale(["glm"], force=True) is True
    for _ in range(200):
        if calls:
            break
        time.sleep(0.02)
    assert calls == [["glm"]]
    # a read already in flight -> no second read starts
    console_reader._READ_IN_FLIGHT.set()
    try:
        assert console_reader.refresh_stale(["glm"], force=True) is False
    finally:
        console_reader._READ_IN_FLIGHT.clear()


def test_open_login_rejects_unknown_provider():
    assert console_reader.open_login("nope")["ok"] is False


# ── route merge: pending, cached browser values, login flow ────────────

def _app(tmp_path):
    app = Flask("test_console_reader")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {"data_dir": tmp_path}
    register_routes(app)
    return app


def test_balance_route_pending_then_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(
        routes_scheduler, "get_harness",
        lambda: types.SimpleNamespace(registry={"m": object()}))
    monkeypatch.setattr(balance, "providers_with_keys",
                        lambda reg: {"qwen": "k"})
    monkeypatch.setattr(
        balance, "fetch_provider_balances",
        lambda keys, refresh=False: {"qwen": {
            "ok": False, "source": "none",
            "error": "no public balance API with a DashScope model key"}})
    monkeypatch.setattr(console_reader, "cached_entries",
                        lambda ps: {p: None for p in ps})
    started = []
    monkeypatch.setattr(console_reader, "refresh_stale",
                        lambda ps, force=False: started.append(force)
                        or True)
    client = _app(tmp_path).test_client()

    body = client.get("/api/loop/balance").get_json()
    q = body["providers"]["qwen"]
    assert q["pending"] is True and q["source"] == "browser"
    assert started == [False]  # background read kicked, not blocking

    monkeypatch.setattr(console_reader, "cached_entries",
                        lambda ps: {p: {
                            "ok": True, "source": "browser",
                            "balance": 5.0, "currency": "USD",
                            "usd_estimate": 5.0, "fetched_at": "t",
                            "cached": True} for p in ps})
    body = client.get("/api/loop/balance").get_json()
    q = body["providers"]["qwen"]
    assert q["source"] == "browser" and q["balance"] == 5.0


def test_balance_route_login_flow(monkeypatch, tmp_path):
    monkeypatch.setattr(console_reader, "open_login",
                        lambda p: {"ok": True,
                                   "status": "login_window_opened",
                                   "url": "https://z.ai/..."})
    body = _app(tmp_path).test_client().get(
        "/api/loop/balance?login=glm").get_json()
    assert body["ok"]
    assert body["login"]["status"] == "login_window_opened"


def test_on_demand_refresh_single_browser_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(
        routes_scheduler, "get_harness",
        lambda: types.SimpleNamespace(registry={"m": object()}))
    monkeypatch.setattr(balance, "providers_with_keys",
                        lambda reg: {"glm": "k", "qwen": "k"})
    fresh = {"glm": {"ok": True, "source": "browser", "balance": 42.0,
                     "currency": "USD", "usd_estimate": 42.0,
                     "fetched_at": "t", "cached": False}}
    read_calls = []
    monkeypatch.setattr(console_reader, "read_providers",
                        lambda ps: read_calls.append(list(ps))
                        or {p: dict(v) for p, v in fresh.items()
                            if p in ps})
    body = _app(tmp_path).test_client().get(
        "/api/loop/balance?refresh=1&provider=glm").get_json()
    assert body["ok"]
    # only the requested provider, with the fresh (blocking) value
    assert list(body["providers"]) == ["glm"]
    assert body["providers"]["glm"]["balance"] == 42.0
    assert read_calls == [["glm"]]


def test_on_demand_refresh_single_api_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(
        routes_scheduler, "get_harness",
        lambda: types.SimpleNamespace(registry={"m": object()}))
    monkeypatch.setattr(balance, "providers_with_keys",
                        lambda reg: {"deepseek": "k", "glm": "k"})
    api_calls = []

    def fake_fetch(keys, refresh=False):
        api_calls.append((dict(keys), refresh))
        return {"deepseek": {"ok": True, "source": "official",
                             "balance": 99.0, "currency": "CNY",
                             "usd_estimate": 13.75,
                             "fetched_at": "t", "cached": False}}

    monkeypatch.setattr(balance, "fetch_provider_balances", fake_fetch)
    body = _app(tmp_path).test_client().get(
        "/api/loop/balance?refresh=1&provider=deepseek").get_json()
    assert body["ok"]
    assert list(body["providers"]) == ["deepseek"]
    assert body["providers"]["deepseek"]["balance"] == 99.0
    assert api_calls == [({"deepseek": "k"}, True)]  # forced, single key
