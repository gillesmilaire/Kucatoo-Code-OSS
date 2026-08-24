"""
Offline tests for subscriber BYOK provider keys (Settings page).

Covers:
- clients.py subscriber_keys store: CRUD round-trip, masking never
  exposes the full key, get_subscriber_overrides map.
- ProviderConfig.get_api_key()/get_api_base() resolving the
  request-scoped user override (core/user_keys.py) ahead of env keys.
- /api/settings/keys routes: 401 without a Clerk user; CRUD with a faked
  ``g.clerk_user_id``; unknown provider rejected.

Everything runs offline against a throwaway tmp clients.db.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading

import pytest
from flask import Flask, g

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.core import user_keys
from model_harness.core.config import ProviderConfig
from model_harness.web import auth as web_auth
from model_harness.web import auth_clerk
from model_harness.web import clients as clients_store
from model_harness.web.routes import register_routes

USER = "user_test_abc123"
KEY = "sk-test-supersecretkey-1234"


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    """Point the clients store at a throwaway db; clear Clerk env."""
    for name in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    auth_clerk.reset_cache()
    clients_store.set_db_path(tmp_path / "data")
    user_keys.clear_user_key_overrides()
    yield
    user_keys.clear_user_key_overrides()
    clients_store.set_db_path(None)
    auth_clerk.reset_cache()


@pytest.fixture
def cfg():
    return ProviderConfig(
        model_id="deepseek-v4-flash",
        provider="deepseek",
        api_base="https://api.deepseek.com",
        api_key_env="DEEPSEEK_TEST_UNSET_KEY",
    )


# ── Store CRUD ──────────────────────────────────────────────────────────

def test_set_get_round_trip():
    assert clients_store.set_subscriber_key(USER, "deepseek", KEY) is True
    row = clients_store.get_subscriber_key(USER, "deepseek")
    assert row["api_key"] == KEY
    assert row["base_url"] is None
    assert row["updated_at"]


def test_set_with_base_url_and_replace():
    clients_store.set_subscriber_key(USER, "kimi", "k-aaaa", "https://cn.example/v1")
    row = clients_store.get_subscriber_key(USER, "kimi")
    assert row["base_url"] == "https://cn.example/v1"
    # Replace keeps one row and updates the key.
    clients_store.set_subscriber_key(USER, "kimi", "k-bbbb")
    row = clients_store.get_subscriber_key(USER, "kimi")
    assert row["api_key"] == "k-bbbb"
    assert row["base_url"] is None  # replace semantics, not merge
    assert len(clients_store.list_subscriber_keys(USER)) == 1


def test_list_masks_full_key():
    clients_store.set_subscriber_key(USER, "deepseek", KEY)
    listed = clients_store.list_subscriber_keys(USER)
    assert len(listed) == 1
    assert listed[0]["key_hint"] == "…1234"
    assert KEY not in str(listed)
    assert "api_key" not in listed[0]


def test_delete():
    clients_store.set_subscriber_key(USER, "glm", "glm-key-9999")
    assert clients_store.delete_subscriber_key(USER, "glm") is True
    assert clients_store.get_subscriber_key(USER, "glm") is None
    assert clients_store.delete_subscriber_key(USER, "glm") is False


def test_get_subscriber_overrides_map():
    clients_store.set_subscriber_key(USER, "deepseek", KEY, "https://x.test/v1")
    clients_store.set_subscriber_key(USER, "qwen", "qw-7777")
    overrides = clients_store.get_subscriber_overrides(USER)
    assert overrides == {
        "deepseek": {"api_key": KEY, "base_url": "https://x.test/v1"},
        "qwen": {"api_key": "qw-7777", "base_url": None},
    }
    assert clients_store.get_subscriber_overrides("") == {}


# ── ProviderConfig override resolution ─────────────────────────────────

def test_config_uses_override_key_and_base(cfg, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_TEST_UNSET_KEY", raising=False)
    assert cfg.get_api_key() is None
    assert cfg.has_api_key() is False
    assert cfg.get_api_base() == "https://api.deepseek.com"

    user_keys.set_user_key_overrides({
        "deepseek": {"api_key": KEY, "base_url": "https://cn.deepseek.test"},
    })
    assert cfg.get_api_key() == KEY
    assert cfg.has_api_key() is True
    assert cfg.get_api_base() == "https://cn.deepseek.test"
    # to_dict (the /api/models payload) reflects the user's key too.
    assert cfg.to_dict()["has_api_key"] is True

    user_keys.clear_user_key_overrides()
    assert cfg.get_api_key() is None
    assert cfg.get_api_base() == "https://api.deepseek.com"


def test_override_only_applies_to_its_provider(cfg):
    user_keys.set_user_key_overrides({"kimi": {"api_key": "k-1", "base_url": None}})
    assert cfg.get_api_key() is None
    assert user_keys.user_key_overrides_active() is True


# ── Runtime bridge (Flask thread → harness background loop) ─────────────
# The mesh/adapters run on a dedicated background asyncio loop; a plain
# ``run_coroutine_threadsafe`` drops the caller's contextvars, so the BYOK
# override set in ``before_request`` never reached ``get_api_key``. The
# runtime bridge must carry the request context across the thread boundary.

def test_runtime_bridge_propagates_byok_overrides():
    from model_harness.web.runtime import HarnessRuntime

    rt = HarnessRuntime()
    loop = asyncio.new_event_loop()
    rt._loop = loop
    rt._started = True  # skip _ensure_started (which builds the harness)
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    user_keys.set_user_key_overrides({
        "deepseek": {"api_key": KEY, "base_url": None},
    })
    try:
        async def probe():
            return user_keys.get_user_key_override("deepseek")

        fut = rt._submit(probe())
        assert fut.result(timeout=5) == {"api_key": KEY, "base_url": None}
    finally:
        user_keys.clear_user_key_overrides()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


# ── Routes ──────────────────────────────────────────────────────────────

def _make_app(tmp_path, clerk_user_id=None):
    """Real Flask app + real routes; optionally fake a signed-in Clerk user."""
    app = Flask("test_subscriber_keys")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    web_auth.init_auth(app)
    register_routes(app)

    if clerk_user_id:
        # Runs after init_auth's before_request (registration order), so
        # it overwrites g.clerk_user_id for the handler.
        @app.before_request
        def _fake_clerk_user():
            g.clerk_user_id = clerk_user_id
    return app


def test_routes_401_without_clerk_user(tmp_path):
    client = _make_app(tmp_path).test_client()
    assert client.get("/api/settings/keys").status_code == 401
    assert client.post("/api/settings/keys",
                       json={"provider": "kimi", "api_key": "x"}).status_code == 401
    assert client.delete("/api/settings/keys/kimi").status_code == 401


def test_routes_crud_with_clerk_user(tmp_path):
    client = _make_app(tmp_path, clerk_user_id=USER).test_client()

    r = client.get("/api/settings/keys")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["keys"] == []
    provider_ids = {p["id"] for p in data["providers"]}
    assert provider_ids == {
        "kimi", "deepseek", "glm", "qwen", "minimax", "openrouter"}
    kimi = next(p for p in data["providers"] if p["id"] == "kimi")
    assert set(kimi["models"]) == {
        "k3", "k3-256k", "kimi-for-coding", "kimi-for-coding-highspeed"}
    assert kimi["api_key_env"] == "KIMI_API_KEY"
    assert kimi["default_base_url"] == "https://api.kimi.com/coding/v1"
    # Console links for the Settings cards (get a key / manage plan).
    assert kimi["links"]["keys_url"] == \
        "https://platform.kimi.com/console/api-keys"
    assert kimi["links"]["plan_url"] == "https://www.kimi.com/code/console"
    deepseek = next(p for p in data["providers"] if p["id"] == "deepseek")
    assert deepseek["links"]["keys_url"].startswith("https://platform.deepseek.com")
    assert deepseek["links"]["plan_url"] == "https://platform.deepseek.com/top_up"
    glm = next(p for p in data["providers"] if p["id"] == "glm")
    assert glm["links"]["plan_url"] == \
        "https://z.ai/manage-apikey/coding-plan/personal/my-plan"
    for p in data["providers"]:
        assert p["links"].get("keys_url")  # every provider has a key page
        assert p["links"].get("plan_url")  # and a plan/billing page

    r = client.post("/api/settings/keys", json={
        "provider": "deepseek", "api_key": KEY,
        "base_url": "https://cn.deepseek.test"})
    assert r.status_code == 200
    keys = r.get_json()["keys"]
    assert keys[0]["provider"] == "deepseek"
    assert keys[0]["key_hint"] == "…1234"
    assert KEY not in str(keys)
    assert clients_store.get_subscriber_key(USER, "deepseek")["api_key"] == KEY

    r = client.delete("/api/settings/keys/deepseek")
    assert r.status_code == 200
    assert r.get_json()["keys"] == []
    assert clients_store.get_subscriber_key(USER, "deepseek") is None


def test_route_rejects_unknown_provider_and_empty_key(tmp_path):
    client = _make_app(tmp_path, clerk_user_id=USER).test_client()
    r = client.post("/api/settings/keys",
                    json={"provider": "anthropic", "api_key": "x"})
    assert r.status_code == 400
    assert r.get_json()["ok"] is False
    r = client.post("/api/settings/keys",
                    json={"provider": "kimi", "api_key": "  "})
    assert r.status_code == 400
    r = client.delete("/api/settings/keys/anthropic")
    assert r.status_code == 400
