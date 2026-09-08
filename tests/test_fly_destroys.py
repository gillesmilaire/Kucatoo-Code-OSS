"""
Offline tests for the D1b scheduled-destroys work (2026-09-08):

1. ``delay_minutes`` on /api/fly/terminate (test-only schedules, 5..10080).
2. The destroys overview: GET /api/fly/destroys — scheduled + recent rows
   with initiated_at / destroy_scheduled_at / overdue and fly, clerk,
   stripe, DNS state + last_sweep_error.
3. Sweep failure surfacing (last_sweep_error) without crashing the route.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import clients as clients_store
from model_harness.web import fly_client
from model_harness.web import routes_fly
from model_harness.web.routes import register_routes

APP = "kucatoo-bob"
EMAIL = "bob@example.com"
PAST = "2026-01-01T00:00:00Z"


class _StubFly:
    """Stand-in FlyClient for the destroys overview + sweep."""

    def __init__(self, apps=None, fail_destroy=False):
        self.apps = apps if apps is not None else []
        self.fail_destroy = fail_destroy
        self.calls = []

    def list_apps(self):
        return [{"name": n} for n in self.apps]

    def list_machines(self, name):
        self.calls.append(("list_machines", name))
        return [{"id": "mid_1", "state": "stopped"}]

    def list_volumes(self, name):
        self.calls.append(("list_volumes", name))
        return [{"id": "vol_1"}]

    def suspend_app(self, name):
        self.calls.append(("suspend", name))
        return {}

    def delete_machine(self, name, mid, force=True):
        self.calls.append(("delete_machine", name, mid))
        return {}

    def delete_volume(self, name, vid):
        self.calls.append(("delete_volume", name, vid))
        return {}

    def delete_app(self, name):
        self.calls.append(("delete_app", name))
        if self.fail_destroy:
            raise fly_client.FlyAPIError("suspended app: machine ops refused")
        return {}


def _seed_client(status="active", **extra):
    clients_store.upsert_from_subscription(
        stripe_customer_id="cus_bob", stripe_subscription_id="sub_bob",
        email=EMAIL, clerk_user_id="user_bob", status=status,
        price_id="price_basic")
    clients_store.update_client_deployment(
        "cus_bob", tier="basic", vm_size="shared-cpu-1x",
        memory_mb=512, volume_gb=2, fly_app=APP,
        subdomain=extra.pop("subdomain", "bob"), test=1)


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLYCTL_PATH", sys.executable)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PAY_HUB_URL", raising=False)
    monkeypatch.delenv("FLY_API_TOKEN", raising=False)
    monkeypatch.delenv("KUCATOO_API_TOKEN", raising=False)
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.delenv("CLERK_SECRET_KEY", raising=False)
    monkeypatch.delenv("CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("VITE_CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("OPERATOR_ALLOWED_EMAILS", raising=False)
    flask_app = Flask("test_fly_destroys")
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


def _backup_ok(monkeypatch):
    monkeypatch.setattr(routes_fly, "_backup_client_volume",
                        lambda name: (True, "backup verified (Drive file f1)"))


def _terminate(client, body=None):
    payload = {"name": APP, "confirm": APP, "reason": "test", "override": True}
    payload.update(body or {})
    return client.post("/api/fly/terminate", json=payload)


def _stub(monkeypatch, stub):
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)


class TestDelayMinutes:
    def test_delay_schedules_in_minutes(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP]))
        _seed_client()
        resp = _terminate(client, {"delay_minutes": 5, "test": True})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["delay_minutes"] == 5
        assert data["initiated_at"]
        due = datetime.fromisoformat(
            data["deletion_scheduled_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        delta = (due - now).total_seconds()
        assert 240 < delta <= 300  # ~5 minutes, not the 7-day grace

    def test_delay_requires_test_flag(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP]))
        _seed_client()
        resp = _terminate(client, {"delay_minutes": 5})
        assert resp.status_code == 400
        assert "test" in resp.get_json()["error"]

    def test_delay_range_validation(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP]))
        _seed_client()
        for bad in (3, 10081, "abc"):
            resp = _terminate(client, {"delay_minutes": bad, "test": True})
            assert resp.status_code == 400

    def test_delay_non_test_row_needs_reason(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP]))
        clients_store.upsert_from_subscription(
            stripe_customer_id="cus_carl",
            stripe_subscription_id="sub_carl", email="carl@example.com",
            clerk_user_id="user_carl", status="canceled",
            price_id="price_basic")
        clients_store.update_client_deployment(
            "cus_carl", tier="basic", vm_size="shared-cpu-1x",
            memory_mb=512, volume_gb=2, fly_app="kucatoo-carl")
        payload = {"name": "kucatoo-carl", "confirm": "kucatoo-carl",
                   "reason": "", "override": True,
                   "delay_minutes": 5, "test": True}
        resp = client.post("/api/fly/terminate", json=payload)
        assert resp.status_code == 400
        assert "written reason" in resp.get_json()["error"]


class TestDestroysOverview:
    def test_scheduled_row_with_states(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP]))
        _seed_client()
        _terminate(client)
        data = client.get("/api/fly/destroys").get_json()
        assert data["ok"] is True
        row = next(r for r in data["rows"] if r["fly_app"] == APP)
        assert row["client_status"] == "pending_deletion"
        assert row["initiated_at"]
        assert row["destroy_scheduled_at"]
        assert row["overdue"] is False
        assert row["test"] is True
        assert row["fly"]["exists"] is True
        assert row["fly"]["machines"] == 1
        assert row["clerk"]["user_id"] == "user_bob"
        assert row["stripe"]["subscription_id"] == "sub_bob"
        assert row["dns"]["subdomain"] == "bob"
        assert row["last_sweep_error"] is None

    def test_overdue_and_recent_after_sweep(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[]))
        _seed_client()
        _terminate(client)
        # Force the schedule into the past, then sweep.
        clients_store.schedule_deletion("cus_bob", PAST)
        data = client.get("/api/fly/destroys").get_json()
        row = next(r for r in data["rows"] if r["fly_app"] == APP)
        assert row["overdue"] is True
        resp = client.post("/api/fly/sweep")
        assert resp.status_code == 200
        assert APP in resp.get_json()["finalized"]
        data = client.get("/api/fly/destroys").get_json()
        row = next(r for r in data["rows"] if r["fly_app"] == APP)
        assert row["client_status"] == "terminated"
        assert row["fly"]["exists"] is False
        assert row["dns"]["cleaned"] is True

    def test_sweep_failure_surfaces_last_error(self, client, monkeypatch):
        _backup_ok(monkeypatch)
        _stub(monkeypatch, _StubFly(apps=[APP], fail_destroy=True))
        _seed_client()
        _terminate(client)
        clients_store.schedule_deletion("cus_bob", PAST)
        resp = client.post("/api/fly/sweep")
        assert resp.status_code == 200
        assert resp.get_json()["finalized"] == []
        data = client.get("/api/fly/destroys").get_json()
        row = next(r for r in data["rows"] if r["fly_app"] == APP)
        assert row["client_status"] == "pending_deletion"
        assert "machine ops refused" in (row["last_sweep_error"] or "")
