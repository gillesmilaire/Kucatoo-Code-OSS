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

    def create_app(self, name):
        self.calls.append(("create_app", name))
        return {}

    def create_volume(self, name, region, size_gb, name_="data"):
        self.calls.append(("create_volume", name, region, size_gb))
        return {"id": self.volume_id}

    def list_volumes(self, name):
        return []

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
    assert data["name"] == "kucatoo-ada"
    row = clients_store.find_client("ada@example.com")
    assert row is not None
    assert row["status"] == "active"
    assert row["fly_app"] == "kucatoo-ada"
    assert row["tier"] == "basic"
    events = clients_store.list_deployment_events()
    assert any(e["event_type"] == "provision" for e in events)
    assert all(e["operator"] == "pay-hub" for e in events if e["operator"])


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


def test_grant_skips_when_already_provisioned(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook",
                json={"event": "grant", "slug": "ada",
                      "email": "ada@example.com"}, headers=headers)
    n_before = len(stub.calls)
    resp = client.post("/api/hosting/hook",
                       json={"event": "grant", "slug": "ada",
                             "email": "ada@example.com"}, headers=headers)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["skipped"] is True
    assert len(stub.calls) == n_before  # no second machine


def test_revoke_suspends(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    headers = _auth()
    client.post("/api/hosting/hook",
                json={"event": "grant", "slug": "ada",
                      "email": "ada@example.com"}, headers=headers)
    resp = client.post("/api/hosting/hook",
                       json={"event": "revoke", "email": "ada@example.com"},
                       headers=headers)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["fly_app"] == "kucatoo-ada"
    assert data["note"] == "suspended"
    assert ("suspend", "kucatoo-ada") in stub.calls


def test_unknown_event_rejected(client):
    resp = client.post("/api/hosting/hook", json={"event": "dance"},
                       headers=_auth())
    assert resp.status_code == 400
