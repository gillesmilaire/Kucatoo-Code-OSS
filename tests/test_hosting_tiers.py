"""
Offline tests for the hosting-tiers schema work in clients.py.

Covers:
- Fresh databases get the deployment columns (tier/vm_size/memory_mb/
  volume_gb) and the deployment_events audit table.
- Migration: a database created with the PRE-tiers clients schema gains
  the new columns on connect, with existing rows intact.
- set_client_deployment() update semantics (non-None overwrites,
  None keeps, unknown customer is a no-op).
- record_deployment_event() / list_deployment_events() round-trip and
  per-app filtering.

Everything runs offline against a throwaway tmp clients.db.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clients as clients_store

CUSTOMER = "cus_test_hosting_123"

# The clients table exactly as it existed before the hosting-tiers work.
_LEGACY_CLIENTS_SCHEMA = """
CREATE TABLE clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clerk_user_id TEXT,
    email TEXT,
    stripe_customer_id TEXT UNIQUE,
    stripe_subscription_id TEXT,
    price_id TEXT,
    status TEXT,
    subdomain TEXT,
    fly_app TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path):
    """Point the clients store at a throwaway db."""
    clients_store.set_db_path(tmp_path / "data")
    yield
    clients_store.set_db_path(None)


def _seed_client(**extra) -> dict:
    row = clients_store.upsert_from_subscription(
        stripe_customer_id=CUSTOMER,
        stripe_subscription_id="sub_test_1",
        email="alice@example.com",
        clerk_user_id="user_alice",
        status="active",
        **extra,
    )
    assert row is not None
    return row


# ── Fresh schema ──────────────────────────────────────────────────────

def test_fresh_db_has_deployment_columns():
    row = _seed_client()
    for column in ("tier", "vm_size", "memory_mb", "volume_gb"):
        assert column in row
        assert row[column] is None


def test_fresh_db_has_deployment_events_table():
    assert clients_store.list_deployment_events() == []


# ── Migration from the pre-tiers schema ───────────────────────────────

def test_migration_adds_columns_to_legacy_db(tmp_path):
    db_file = tmp_path / "data" / "clients.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_file) as db:
        db.executescript(_LEGACY_CLIENTS_SCHEMA)
        db.execute(
            "INSERT INTO clients (clerk_user_id, email, stripe_customer_id,"
            " status, created_at, updated_at)"
            " VALUES ('user_bob', 'bob@example.com', ?, 'active',"
            " '2026-08-01T00:00:00Z', '2026-08-01T00:00:00Z')",
            (CUSTOMER,))

    # Any store call connects, which runs the migration.
    row = clients_store.get_client(CUSTOMER)
    assert row is not None
    assert row["email"] == "bob@example.com"  # pre-existing data intact
    assert row["tier"] is None
    assert row["vm_size"] is None
    assert row["memory_mb"] is None
    assert row["volume_gb"] is None

    # Migration is idempotent — a second connect does not fail.
    assert clients_store.get_client(CUSTOMER) is not None


def test_migration_is_a_noop_on_fresh_db():
    _seed_client()
    # _connect ran _migrate twice already (upsert + get); columns appear
    # exactly once.
    with sqlite3.connect(clients_store._db_file()) as db:
        names = [r[1] for r in db.execute("PRAGMA table_info(clients)")]
    assert names.count("tier") == 1


# ── set_client_deployment ─────────────────────────────────────────────

def test_set_client_deployment_updates_fields():
    _seed_client()
    assert clients_store.set_client_deployment(
        CUSTOMER,
        tier="basic",
        vm_size="shared-cpu-1x",
        memory_mb=512,
        volume_gb=3,
        fly_app="kucatoo-alice",
        subdomain="alice",
    ) is True
    row = clients_store.get_client(CUSTOMER)
    assert row["tier"] == "basic"
    assert row["vm_size"] == "shared-cpu-1x"
    assert row["memory_mb"] == 512
    assert row["volume_gb"] == 3
    assert row["fly_app"] == "kucatoo-alice"
    assert row["subdomain"] == "alice"


def test_set_client_deployment_none_fields_keep_stored_values():
    _seed_client()
    clients_store.set_client_deployment(CUSTOMER, tier="basic", memory_mb=512)
    # A partial update (e.g. a RAM-only upgrade) keeps the other fields.
    assert clients_store.set_client_deployment(CUSTOMER, memory_mb=1024) is True
    row = clients_store.get_client(CUSTOMER)
    assert row["tier"] == "basic"
    assert row["memory_mb"] == 1024


def test_set_client_deployment_noop_cases():
    _seed_client()
    assert clients_store.set_client_deployment(CUSTOMER) is False  # no fields
    assert clients_store.set_client_deployment(
        "cus_unknown", tier="basic") is False  # no such customer
    assert clients_store.set_client_deployment("", tier="basic") is False


# ── deployment_events audit trail ─────────────────────────────────────

def test_deployment_event_round_trip():
    _seed_client()
    client_id = clients_store.get_client(CUSTOMER)["id"]
    detail = json.dumps({"tier": {"old": "basic", "new": "plus"},
                         "memory_mb": {"old": 512, "new": 1024}})
    assert clients_store.record_deployment_event(
        "tier_change",
        fly_app="kucatoo-alice",
        client_id=client_id,
        operator="operator@example.com",
        reason="customer upgraded",
        detail=detail,
    ) is True

    events = clients_store.list_deployment_events()
    assert len(events) == 1
    event = events[0]
    assert event["event_type"] == "tier_change"
    assert event["fly_app"] == "kucatoo-alice"
    assert event["client_id"] == client_id
    assert event["operator"] == "operator@example.com"
    assert event["reason"] == "customer upgraded"
    assert json.loads(event["detail"])["tier"]["new"] == "plus"
    assert event["created_at"]


def test_deployment_events_filter_by_app_and_order():
    clients_store.record_deployment_event("provision", fly_app="kucatoo-a")
    clients_store.record_deployment_event("provision", fly_app="kucatoo-b")
    clients_store.record_deployment_event("destroy", fly_app="kucatoo-a")

    a_events = clients_store.list_deployment_events(fly_app="kucatoo-a")
    assert [e["event_type"] for e in a_events] == ["destroy", "provision"]
    assert all(e["fly_app"] == "kucatoo-a" for e in a_events)
    assert len(clients_store.list_deployment_events()) == 3


def test_deployment_event_requires_type():
    assert clients_store.record_deployment_event("") is False
    assert clients_store.record_deployment_event(None) is False
