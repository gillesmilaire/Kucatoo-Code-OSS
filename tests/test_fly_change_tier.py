"""
Offline tests for the tier change flow (``/api/fly/change-tier``, plan §3).

Covers the ordered flow: validation (unknown app / shrink / no-op),
billing-first with proration (embedded Stripe spine) and revert on fly
failure, the REST machine/volume updates, clients.db persistence + audit,
and the best-effort health check. No network: the fly client is stubbed
and the Stripe REST helpers are monkeypatched.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import clients as clients_store
from model_harness.web import routes_billing
from model_harness.web import routes_fly
from model_harness.web.routes import register_routes

APP = "kucatoo-alice"
EMAIL = "alice@example.com"


class _StubFly:
    """Stand-in FlyClient for the REST tier-change path."""

    def __init__(self, fail=None):
        self.calls = []
        self.machines = [{"id": "mid_1"}]
        self.volumes = [{"id": "vol_1", "name": "data"}]
        self.fail = fail  # "list_machines" -> raise FlyAPIError

    def list_machines(self, name):
        self.calls.append(("list_machines", name))
        if self.fail == "list_machines":
            raise _boom()
        return self.machines

    def update_machine(self, name, mid, config):
        self.calls.append(("update_machine", name, mid, config))
        return {}

    def list_volumes(self, name):
        self.calls.append(("list_volumes", name))
        return self.volumes

    def extend_volume(self, name, vid, size_gb):
        self.calls.append(("extend_volume", name, vid, size_gb))
        return {}


def _boom():
    from model_harness.web import fly_client
    return fly_client.FlyAPIError("boom", status=500, body="boom")


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLYCTL_PATH", sys.executable)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.setenv("STRIPE_PRICE_ID_PLUS", "price_plus")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    monkeypatch.delenv("FLY_API_TOKEN", raising=False)
    flask_app = Flask("test_change_tier")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "p",
        "responses_dir": tmp_path / "r",
        "log_dir": tmp_path / "l",
    }
    web_auth.init_auth(flask_app)
    register_routes(flask_app)
    # Seed a Basic client (512 MB, 2 GB volume) with a fly app.
    row = clients_store.upsert_from_subscription(
        stripe_customer_id="cus_alice",
        stripe_subscription_id="sub_alice",
        email=EMAIL, clerk_user_id="user_alice",
        status="active", price_id="price_basic")
    assert row is not None
    clients_store.update_client_deployment(
        "cus_alice", tier="basic", vm_size="shared-cpu-1x",
        memory_mb=512, volume_gb=2, fly_app=APP)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


def _change(client, tier="plus", volume_gb=3, name=APP):
    return client.post("/api/fly/change-tier",
                       json={"name": name, "tier": tier,
                             "volume_gb": volume_gb})


# ── validation ─────────────────────────────────────────────────────────

def test_unknown_app_rejected(client):
    resp = _change(client, name="kucatoo-nobody")
    assert resp.status_code == 400
    assert "no client row" in resp.get_json()["error"]


def test_volume_shrink_rejected(client):
    resp = _change(client, tier="basic", volume_gb=1)
    assert resp.status_code == 400
    assert "shrink" in resp.get_json()["error"]


def test_noop_change_rejected(client):
    resp = _change(client, tier="basic", volume_gb=2)
    assert resp.status_code == 400
    assert "already" in resp.get_json()["error"]


def test_unknown_tier_rejected(client):
    resp = _change(client, tier="mega")
    assert resp.status_code == 400


# ── happy path (REST, billing off) ─────────────────────────────────────

def test_upgrade_updates_machine_and_volume(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    monkeypatch.setattr(routes_fly, "_health_check",
                        lambda name: (True, "http 200"))
    resp = _change(client, tier="plus", volume_gb=3)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["ok"] is True
    assert data["new"]["tier"] == "plus"
    kinds = [c[0] for c in stub.calls]
    assert kinds == ["list_machines", "update_machine",
                     "list_volumes", "extend_volume"]
    _, _, _, config = stub.calls[1]
    assert config["guest"]["memory_mb"] == 1024
    assert config["image"].startswith("registry.fly.io/kucatoo-code:full")
    assert stub.calls[3][3] == 3  # extend to 3 GB
    assert data["billing_note"] == "billing not configured — skipped"
    assert data["health"] == {"ok": True, "detail": "http 200"}
    # clients.db updated + audit written.
    row = clients_store.find_client(EMAIL)
    assert row["tier"] == "plus"
    assert row["memory_mb"] == 1024
    assert row["volume_gb"] == 3
    events = clients_store.list_deployment_events(fly_app=APP)
    assert events[0]["event_type"] == "tier_change"
    assert "plus" in events[0]["detail"]


def test_downgrade_memory_only(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    monkeypatch.setattr(routes_fly, "_health_check",
                        lambda name: (False, "timeout"))
    # Start from Plus so a downgrade is meaningful.
    clients_store.update_client_deployment(
        "cus_alice", tier="plus", memory_mb=1024, volume_gb=3)
    resp = _change(client, tier="basic", volume_gb=3)  # disk stays
    data = resp.get_json()
    assert resp.status_code == 200
    _, _, _, config = stub.calls[1]
    assert config["guest"]["memory_mb"] == 512
    assert config["image"].startswith("registry.fly.io/kucatoo-code:slim")
    kinds = [c[0] for c in stub.calls]
    assert "extend_volume" not in kinds  # no disk change
    assert data["health"] == {"ok": False, "detail": "timeout"}


# ── billing-first + revert (embedded Stripe spine) ─────────────────────

def test_stripe_updated_before_fly_and_reverted_on_failure(client, monkeypatch):
    stub = _StubFly(fail="list_machines")
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    calls = []

    def fake_update(sub_id, price_id):
        calls.append((sub_id, price_id))
        return True, None

    monkeypatch.setattr(routes_fly, "update_subscription_price", fake_update)
    resp = _change(client, tier="plus", volume_gb=3)
    data = resp.get_json()
    assert resp.status_code == 500
    assert "fly change failed" in data["error"]
    # Billing moved first to the NEW price, then reverted to the OLD price.
    assert calls == [("sub_alice", "price_plus"), ("sub_alice", "price_basic")]
    assert data["revert"] == "reverted to the previous price"
    # Failure is audited; the row keeps the OLD tier.
    row = clients_store.find_client(EMAIL)
    assert row["tier"] == "basic"
    events = clients_store.list_deployment_events(fly_app=APP)
    assert events[0]["event_type"] == "tier_change_failed"


def test_stripe_failure_stops_before_fly(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(routes_fly, "update_subscription_price",
                        lambda sub, price: (False, "no such price"))
    resp = _change(client, tier="plus", volume_gb=3)
    assert resp.status_code == 502
    assert stub.calls == []  # fly.io never touched
