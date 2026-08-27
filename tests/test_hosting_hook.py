"""
Offline tests for the pay-hub provision hook
(``routes_hosting.py``, hosting plan §7).

Covers: the route is reachable WITHOUT the /api/* credential (its own
bearer token is the auth — the app is locked with API_TOKEN to prove the
exemption), token rejection, grant → provision through routes_fly
(stubbed REST client) + client row + audit, grant idempotence, revoke →
suspend, and unknown events.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import clients as clients_store
from model_harness.web import routes_fly
from model_harness.web.routes import register_routes

HOOK = "hook-token-xyz"


class _StubFly:
    """Stand-in FlyClient for the hook's REST provision path."""

    def __init__(self):
        self.calls = []
        self.volume_id = "vol_1"
        self.machine_id = "mid_1"

    def create_app(self, name, region="fra"):
        self.calls.append(("create_app", name, region))
        return {}

    def create_volume(self, name, region, size_gb, name_="data"):
        self.calls.append(("create_volume", name, region, size_gb))
        return {"id": self.volume_id}

    def list_volumes(self, name):
        return []

    def list_machines(self, name):
        return [{"id": self.machine_id}]

    def update_machine(self, name, mid, config_update):
        self.calls.append(("update_machine", name, mid, config_update))
        return {}

    def extend_volume(self, name, vid, size_gb):
        self.calls.append(("extend_volume", name, vid, size_gb))
        return {}

    def create_machine(self, name, config, region=None, name_=None):
        self.calls.append(("create_machine", name, config, region))
        return {"id": self.machine_id}

    def wait_for_state(self, name, mid, state="started", timeout=60,
                       instance_id=None):
        self.calls.append(("wait", name, mid))
        return {}

    def allocate_shared_ipv4(self, name):
        self.calls.append(("ip", name))
        return {}

    def add_certificate(self, name, hostname):
        self.calls.append(("cert", name, hostname))
        return {}

    def create_release(self, name, image, memory_mb, region):
        self.calls.append(("release", name, image, memory_mb, region))
        return {"version": 1}

    def suspend_app(self, name):
        self.calls.append(("suspend", name))
        return {}


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOSTING_HOOK_TOKEN", HOOK)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    monkeypatch.delenv("FLY_API_TOKEN", raising=False)
    # Lock the API with a credential so the guard exemption is exercised.
    monkeypatch.setenv("API_TOKEN", "owner-token")
    flask_app = Flask("test_hosting_hook")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "p",
        "responses_dir": tmp_path / "r",
        "log_dir": tmp_path / "l",
    }
    web_auth.init_auth(flask_app)
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


def _auth():
    return {"Authorization": f"Bearer {HOOK}"}


def test_hook_requires_token(client):
    resp = client.post("/api/hosting/hook",
                       json={"event": "grant", "email": "ada@example.com"})
    assert resp.status_code == 401


def test_hook_unconfigured_503(client, monkeypatch):
    monkeypatch.delenv("HOSTING_HOOK_TOKEN")
    resp = client.post("/api/hosting/hook",
                       json={"event": "grant", "email": "ada@example.com"})
    assert resp.status_code == 503


def test_grant_provisions_and_audits(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com"},
        headers=_auth())
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["ok"] is True
    assert data["deploy"] == "done"
    assert data["name"].startswith("kucatoo-client-")
    row = clients_store.find_client("ada@example.com")
    assert row is not None
    assert row["status"] == "active"
    assert row["fly_app"].startswith("kucatoo-client-")
    assert row["slug"].startswith("client-")
    assert row["tier"] == "basic"
    events = clients_store.list_deployment_events()
    assert any(e["event_type"] == "provision" for e in events)
    assert all(e["operator"] == "pay-hub" for e in events if e["operator"])


def test_grant_stores_display_name(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "display_name": "Acme storefront"}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["display_name"] == "Acme storefront"


def test_grant_defaults_display_name(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com"},
        headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["display_name"]  # non-empty memorable default


def test_grant_honors_region(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "region": "lhr"}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["region"] == "lhr"
    app_calls = [c for c in stub.calls if c[0] == "create_app"]
    assert app_calls and app_calls[0][2] == "lhr"


def test_grant_invalid_region_rejected(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "region": "not_a_region"}, headers=_auth())
    assert resp.status_code == 400


def test_resolve_region_default_and_validation(monkeypatch):
    monkeypatch.delenv("FLY_APP_REGION", raising=False)
    region, err = routes_fly._resolve_region("")
    assert err is None and region == "fra"  # default
    region, err = routes_fly._resolve_region("LHR")
    assert err is None and region == "lhr"  # lowercased
    region, err = routes_fly._resolve_region("nope")
    assert region is None and err


def test_client_env_tier_scoped_provider_keys(monkeypatch):
    """Only the shared-model key (DeepSeek) reaches an entitled VM; BYOK-only
    Micro gets none; the operator's other provider keys never leak."""
    provider_keys = ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY", "GLM_API_KEY",
                     "KIMI_API_KEY", "MINIMAX_API_KEY", "MINIMAX_GROUP_ID",
                     "MOONSHOT_API_KEY", "TAVILY_API_KEY")
    for k in provider_keys:
        monkeypatch.delenv(k, raising=False)
        monkeypatch.setenv(k, "op-" + k)

    micro = routes_fly._client_env("micro")
    for k in provider_keys:
        assert k not in micro, k  # BYOK-only: no operator keys at all

    basic = routes_fly._client_env("basic")
    assert basic.get("DEEPSEEK_API_KEY") == "op-DEEPSEEK_API_KEY"
    for k in provider_keys:
        if k != "DEEPSEEK_API_KEY":
            assert k not in basic, k

    assert micro["API_TOKEN"] and basic["API_TOKEN"]
    assert micro["API_TOKEN"] != basic["API_TOKEN"]


def test_grant_unique_names_across_email_collisions(client, monkeypatch):
    """Two emails that normalize to the same slug get distinct app names."""
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com"}, headers=headers)
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ad-a@example.com"}, headers=headers)
    a = clients_store.find_client("ada@example.com")
    b = clients_store.find_client("ad-a@example.com")
    assert a["fly_app"].startswith("kucatoo-client-")
    assert b["fly_app"].startswith("kucatoo-client-")
    assert a["fly_app"] != b["fly_app"]


def test_grant_honors_plan_tier_and_extra_volume(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly", "storage_gb": 2}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "plus"
    assert row["volume_gb"] == 5  # plus default 3 + 2 extra GB
    volumes = [c for c in stub.calls if c[0] == "create_volume"]
    assert volumes and volumes[0][3] == 5


def test_grant_plan_default_volume_when_no_extra(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly"}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "plus"
    assert row["volume_gb"] == 3


def test_grant_snaps_invalid_volume_up_to_offered(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly", "storage_gb": 2}, headers=_auth())  # 2+2=4 → 5
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "basic"
    assert row["volume_gb"] == 5


def test_grant_unknown_plan_falls_back_to_basic(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "not_a_tier_monthly"}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "basic"


def test_grant_upgrades_existing_client(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    # First: provision at micro.
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "micro_monthly"}, headers=headers)
    assert clients_store.find_client("ada@example.com")["tier"] == "micro"
    # Second: upgrade to plus (same client → change, not re-provision).
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly"}, headers=headers)
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "plus"
    assert row["memory_mb"] == 1024
    assert row["volume_gb"] == 3
    assert any(c[0] == "update_machine" for c in stub.calls)


def test_grant_downgrade_refuses_volume_shrink(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly"}, headers=headers)  # volume 3
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly"}, headers=headers)  # volume 2 → shrink
    assert resp.status_code == 400
    assert "volume shrink" in resp.get_json()["error"]


def test_grant_downgrade_same_volume_allowed(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly"}, headers=headers)  # plus, volume 3
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly", "storage_gb": 1}, headers=headers)  # 2+1=3
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "basic"
    assert row["memory_mb"] == 512
    assert row["volume_gb"] == 3


def test_change_event_applies_plan_change(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "micro_monthly"}, headers=headers)
    resp = client.post("/api/hosting/hook", json={
        "event": "change", "slug": "ada", "email": "ada@example.com",
        "plan": "plus_monthly"}, headers=headers)
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["tier"] == "plus"


def test_grant_persists_bandwidth_tier(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly", "bandwidth": "large"}, headers=_auth())
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["bandwidth"] == "large"


def test_revoke_enters_limbo_then_grant_resumes(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly"}, headers=headers)

    # Cancel → limbo: status pending_deletion + a scheduled destroy, but the
    # VM is NOT suspended (read/download stays available).
    resp = client.post("/api/hosting/hook",
                       json={"event": "revoke", "email": "ada@example.com"},
                       headers=headers)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["status"] == "pending_deletion"
    assert data["deletion_scheduled_at"]
    assert not any(c[0] == "suspend" for c in stub.calls)  # no suspend
    row = clients_store.find_client("ada@example.com")
    assert row["status"] == "pending_deletion"
    assert row["deletion_scheduled_at"]

    # Re-subscribe within the week → resume: active + schedule cleared.
    resp = client.post("/api/hosting/hook", json={
        "event": "grant", "slug": "ada", "email": "ada@example.com",
        "plan": "basic_monthly"}, headers=headers)
    assert resp.status_code == 200
    row = clients_store.find_client("ada@example.com")
    assert row["status"] == "active"
    assert row["deletion_scheduled_at"] is None


def test_unknown_event_rejected(client):
    resp = client.post("/api/hosting/hook", json={"event": "dance"},
                       headers=_auth())
    assert resp.status_code == 400
