"""
Offline tests for the termination safeguards (plan §4):
``/api/fly/terminate``, ``/api/fly/terminate-undo``, ``/api/fly/sweep``,
and the destroy guard for client-row apps.

No network: the fly client is stubbed and the backup pull/upload is
monkeypatched (the real backup needs flyctl ssh + Drive — operator-side
only). Covers the ordered flow: pre-checks (active subscription needs an
override + reason) → backup-first (no verified backup → no destroy,
overrideable) → soft-delete (suspend + scheduled destroy) → undo → sweep
(destroy + DNS-cleanup note + status terminated, row kept) → audit.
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

APP = "kucatoo-alice"
EMAIL = "alice@example.com"
PAST = "2026-01-01T00:00:00Z"


class _StubFly:
    """Stand-in FlyClient for the termination REST path."""

    def __init__(self):
        self.calls = []

    def suspend_app(self, name):
        self.calls.append(("suspend", name))
        return {}

    def resume_app(self, name):
        self.calls.append(("resume", name))
        return {}

    def list_machines(self, name):
        self.calls.append(("list_machines", name))
        return [{"id": "mid_1"}]

    def list_volumes(self, name):
        self.calls.append(("list_volumes", name))
        return [{"id": "vol_1", "name": "data"}]

    def delete_machine(self, name, mid, force=True):
        self.calls.append(("delete_machine", name, mid))
        return {}

    def delete_volume(self, name, vid):
        self.calls.append(("delete_volume", name, vid))
        return {}

    def delete_app(self, name):
        self.calls.append(("delete_app", name))
        return {}

    def list_apps(self):
        return []


def _seed_client(status="active", **extra):
    row = clients_store.upsert_from_subscription(
        stripe_customer_id="cus_alice", stripe_subscription_id="sub_alice",
        email=EMAIL, clerk_user_id="user_alice", status=status,
        price_id="price_basic")
    assert row is not None
    clients_store.update_client_deployment(
        "cus_alice", tier="basic", vm_size="shared-cpu-1x",
        memory_mb=512, volume_gb=2, fly_app=APP,
        subdomain=extra.pop("subdomain", "alice"))
    return row


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLYCTL_PATH", sys.executable)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    monkeypatch.delenv("FLY_API_TOKEN", raising=False)
    flask_app = Flask("test_fly_terminate")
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


def _terminate(client, name=APP, confirm=APP, reason="", override=False):
    return client.post("/api/fly/terminate",
                       json={"name": name, "confirm": confirm,
                             "reason": reason, "override": override})


def _backup_ok(monkeypatch, ok=True):
    monkeypatch.setattr(routes_fly, "_backup_client_volume",
                        lambda name: (ok, "backup verified (Drive file f1)"
                                      if ok else "Drive upload not verified"))


# ── destroy guard ──────────────────────────────────────────────────────

def test_destroy_refuses_client_row_apps(client):
    _seed_client()
    resp = client.post("/api/fly/destroy",
                       json={"app": APP, "confirm": APP})
    assert resp.status_code == 400
    assert "use terminate" in resp.get_json()["error"]


def test_destroy_still_works_for_rowless_apps(client, monkeypatch):
    monkeypatch.setattr(routes_fly, "_run_flyctl",
                        lambda args, timeout=30: (0, "destroyed"))
    resp = client.post("/api/fly/destroy",
                       json={"app": "kucatoo-stray", "confirm": "kucatoo-stray"})
    assert resp.status_code == 200


# ── pre-checks + backup-first ──────────────────────────────────────────

def test_active_subscription_requires_override(client, monkeypatch):
    _seed_client(status="active")
    _backup_ok(monkeypatch)
    resp = _terminate(client)
    assert resp.status_code == 409
    assert resp.get_json()["requires_override"] is True


def test_override_requires_reason(client, monkeypatch):
    _seed_client(status="active")
    _backup_ok(monkeypatch)
    resp = _terminate(client, reason="", override=True)
    assert resp.status_code == 400
    assert "reason" in resp.get_json()["error"]


def test_no_verified_backup_no_terminate(client, monkeypatch):
    _seed_client(status="canceled")
    _backup_ok(monkeypatch, ok=False)
    resp = _terminate(client)
    assert resp.status_code == 500
    assert "no verified backup" in resp.get_json()["error"]


def test_backup_failure_overrideable_with_reason(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    _seed_client(status="active")
    _backup_ok(monkeypatch, ok=False)
    resp = _terminate(client, reason="customer demanded", override=True)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["backup"]["ok"] is False
    assert data["status"] == "pending_deletion"


# ── happy path: soft-delete + undo + sweep ─────────────────────────────

def test_terminate_suspends_and_schedules(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    _seed_client(status="canceled")
    _backup_ok(monkeypatch)
    resp = _terminate(client)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["suspended"] is True
    assert data["deletion_scheduled_at"] > "2026-08-16T00:00:00Z"
    assert ("suspend", APP) in stub.calls
    row = clients_store.find_client(EMAIL)
    assert row["status"] == "pending_deletion"
    assert row["deletion_scheduled_at"] == data["deletion_scheduled_at"]
    events = clients_store.list_deployment_events(fly_app=APP)
    kinds = [e["event_type"] for e in events]
    assert kinds[0] == "pending_deletion"
    assert "terminate_requested" in kinds


def test_undo_restores_and_resumes(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    _seed_client(status="canceled")
    _backup_ok(monkeypatch)
    _terminate(client)
    resp = client.post("/api/fly/terminate-undo", json={"name": APP})
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["resumed"] is True
    assert ("resume", APP) in stub.calls
    assert clients_store.find_client(EMAIL)["status"] == "active"
    events = clients_store.list_deployment_events(fly_app=APP)
    assert events[0]["event_type"] == "terminate_undone"


def test_sweep_destroys_due_apps(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    _seed_client(status="canceled")
    assert clients_store.schedule_deletion("cus_alice", PAST) is True
    resp = client.post("/api/fly/sweep")
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["finalized"] == [APP]
    kinds = [c[0] for c in stub.calls]
    assert kinds == ["list_machines", "delete_machine",
                     "list_volumes", "delete_volume", "delete_app"]
    row = clients_store.find_client(EMAIL)
    assert row["status"] == "terminated"  # row kept — audit/billing record
    events = clients_store.list_deployment_events(fly_app=APP)
    kinds = [e["event_type"] for e in events]
    assert kinds[0] == "terminated"
    assert "dns_cleanup" in kinds  # Alibaba CNAME record deleted on sweep


def test_apps_listing_runs_lazy_sweep(client, monkeypatch):
    stub = _StubFly()
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
    _seed_client(status="canceled")
    assert clients_store.schedule_deletion("cus_alice", PAST) is True
    data = client.get("/api/fly/apps").get_json()
    assert data["ok"] is True
    assert clients_store.find_client(EMAIL)["status"] == "terminated"
