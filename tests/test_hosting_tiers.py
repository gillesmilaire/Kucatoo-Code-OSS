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
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clients as clients_store
from model_harness.web import hosting_tiers

CUSTOMER = "cus_test_hosting_123"

REPO_ROOT = Path(__file__).resolve().parent.parent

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


def test_multi_instance_migration_rebuilds_and_preserves(tmp_path):
    """The legacy stripe_customer_id UNIQUE is dropped so a customer can hold
    several instances; existing rows survive the rebuild."""
    db_file = tmp_path / "data" / "clients.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_file) as db:
        db.executescript("""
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
                tier TEXT,
                vm_size TEXT,
                memory_mb INTEGER,
                volume_gb INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deletion_scheduled_at TEXT,
                bandwidth TEXT,
                slug TEXT,
                custom_domain TEXT,
                custom_domain_status TEXT
            );
        """)
        db.execute(
            "INSERT INTO clients (clerk_user_id, email, stripe_customer_id,"
            " stripe_subscription_id, status, tier, created_at, updated_at)"
            " VALUES ('user_bob', 'bob@example.com', 'cus_1', 'sub_1',"
            " 'active', 'micro', 'x', 'x')")
    # Any connect triggers the rebuild migration.
    row = clients_store.find_client('bob@example.com')
    assert row is not None and row["stripe_subscription_id"] == "sub_1"
    # The legacy customer_id UNIQUE is gone: a second instance (same customer,
    # different subscription) is now allowed.
    clients_store.ensure_client(
        'bob@example.com', stripe_subscription_id='sub_2', status='active')
    assert len(clients_store.list_clients_for('bob@example.com')) == 2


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


# ── Slim/full image split (Dockerfile + requirements) ─────────────────
# The tier picker deploys kucatoo-code:slim (Micro/Basic) vs
# kucatoo-code:full (Plus/Pro); these tests pin the split so a
# requirements "freeze" can never silently pull the heavy stack back
# into the slim image.

def _requirement_pins(text: str) -> set:
    pins = set()
    for line in text.splitlines():
        pinned = line.split("#", 1)[0].strip()
        if not pinned or pinned.startswith("-"):
            continue
        name = pinned.split("==")[0].split(">=")[0].split("<=")[0].strip()
        if name:
            pins.add(name.lower())
    return pins


def test_heavy_stack_lives_only_in_requirements_full():
    base = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    full = (REPO_ROOT / "requirements-full.txt").read_text(encoding="utf-8")
    heavy = {"chromadb", "onnxruntime", "sentence-transformers",
             "huggingface_hub", "tokenizers", "hf-xet"}
    base_pins = _requirement_pins(base)
    full_pins = _requirement_pins(full)
    for name in heavy:
        assert name not in base_pins, (
            f"{name} must not be in requirements.txt (slim installs it)")
        assert name in full_pins, (
            f"{name} missing from requirements-full.txt")
    # torch never appears as a pip requirement — the Dockerfile installs
    # the CPU wheel itself, and only for the full flavor.
    assert "torch" not in base_pins
    assert "torch" not in full_pins


def test_dockerfile_has_build_arg_split():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG BUILD=full" in dockerfile  # default keeps operator behavior
    assert 'if [ "$BUILD" = "full" ]' in dockerfile
    assert "requirements.txt" in dockerfile
    assert "requirements-full.txt" in dockerfile
    assert "https://download.pytorch.org/whl/cpu" in dockerfile
    assert "kucatoo-code:slim" in dockerfile
    assert "kucatoo-code:full" in dockerfile


# ── tier_config (owner toggles, plan §6) ───────────────────────────────

def test_tier_config_seeded_with_defaults():
    _seed_client()  # any connect seeds the catalog rows
    rows = {r["tier"]: r for r in clients_store.list_tier_config()}
    assert set(rows) == {"micro", "basic", "plus", "pro"}
    assert rows["micro"]["enabled"] == 1
    assert rows["pro"]["enabled"] == 0  # hidden until defined
    assert rows["micro"]["memory_mb"] == 256
    assert rows["basic"]["memory_mb"] == 512
    assert rows["basic"]["image_tag"] == hosting_tiers.SLIM_IMAGE
    assert rows["plus"]["image_tag"] == hosting_tiers.FULL_IMAGE


def test_seeding_is_idempotent():
    _seed_client()
    _seed_client()  # a second connect must not duplicate or fail
    assert len(clients_store.list_tier_config()) == 4


def test_tier_toggle_round_trip():
    assert clients_store.set_tier_enabled("basic", False) is True
    assert clients_store.get_tier_config("basic")["enabled"] == 0
    assert clients_store.set_tier_enabled("basic", True) is True
    assert clients_store.get_tier_config("basic")["enabled"] == 1
    assert clients_store.set_tier_enabled("nope", True) is False
    assert clients_store.set_tier_enabled("", True) is False


def test_find_client_matches_email_or_ids():
    _seed_client()  # email alice@example.com, clerk user_alice, CUSTOMER
    assert clients_store.find_client("alice@example.com") is not None
    assert clients_store.find_client(CUSTOMER) is not None
    assert clients_store.find_client("user_alice") is not None
    assert clients_store.find_client("nobody@nowhere") is None
    assert clients_store.find_client("") is None


# ── hosting_tiers catalog (picker payload + resolve) ───────────────────

def test_picker_payload_flags_and_price_gate(monkeypatch):
    monkeypatch.delenv("STRIPE_PRICE_ID", raising=False)
    monkeypatch.delenv("STRIPE_PRICE_ID_MICRO", raising=False)
    monkeypatch.delenv("STRIPE_PRICE_ID_PLUS", raising=False)
    payload = {t["tier"]: t for t in hosting_tiers.picker_payload()}
    assert payload["basic"]["enabled"] is True
    assert payload["pro"]["enabled"] is False
    assert payload["micro"]["price_gated"] is True  # env unset
    assert payload["basic"]["volumes_gb"] == [1, 2, 3, 5]
    monkeypatch.setenv("STRIPE_PRICE_ID_PLUS", "price_plus")
    payload2 = {t["tier"]: t for t in hosting_tiers.picker_payload()}
    assert payload2["plus"]["price_gated"] is False
    assert payload2["plus"]["price_id"] == "price_plus"


def test_resolve_tier_validation(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.setenv("STRIPE_PRICE_ID_MICRO", "price_micro")
    monkeypatch.setenv("STRIPE_PRICE_ID_PLUS", "price_plus")
    params, err = hosting_tiers.resolve_tier("basic", 2)
    assert err is None
    assert params["memory_mb"] == 512
    assert params["vm_size"] == "shared-cpu-1x"
    assert params["image_tag"] == hosting_tiers.SLIM_IMAGE
    assert params["volume_gb"] == 2
    assert params["price_id"] == "price_basic"
    # Pro is disabled by default; unknown tier; bad volume; missing env.
    assert hosting_tiers.resolve_tier("pro", 3)[1]
    assert hosting_tiers.resolve_tier("mega", 1)[1]
    assert hosting_tiers.resolve_tier("basic", 6)[1]
    assert hosting_tiers.resolve_tier("basic", None)[1]
    monkeypatch.delenv("STRIPE_PRICE_ID_PLUS")
    assert hosting_tiers.resolve_tier("plus", 3)[1]  # price gated


def test_resolve_tier_respects_db_toggles(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.setenv("STRIPE_PRICE_ID_PLUS", "price_plus")
    _seed_client()
    assert clients_store.set_tier_enabled("plus", False) is True
    rows = clients_store.list_tier_config()
    assert hosting_tiers.resolve_tier("plus", 1, rows)[1]  # toggled off
    assert hosting_tiers.resolve_tier("basic", 1, rows)[0] is not None


def test_resolve_tier_without_price_requirement(monkeypatch):
    # The pay-hub hook path: the hub verified the entitlement, so the
    # env price gate is skipped — everything else still enforced.
    monkeypatch.delenv("STRIPE_PRICE_ID_PLUS", raising=False)
    params, err = hosting_tiers.resolve_tier("plus", 3, require_price=False)
    assert err is None
    assert params["tier"] == "plus"
    assert params["price_id"] == ""
    assert params["image_tag"] == hosting_tiers.FULL_IMAGE
    assert hosting_tiers.resolve_tier("mega", 1, require_price=False)[1]
    assert hosting_tiers.resolve_tier("basic", 9, require_price=False)[1]


def test_ensure_client_creates_and_reuses():
    row = clients_store.ensure_client("new@example.com", status="active")
    assert row is not None
    assert row["status"] == "active"
    assert row["stripe_customer_id"] is None
    # A second ensure reuses the row instead of duplicating it.
    row2 = clients_store.ensure_client("new@example.com", status="trialing")
    assert row2["id"] == row["id"]
    assert clients_store.ensure_client("") is None


def test_update_client_deployment_matches_by_email():
    clients_store.ensure_client("hook@example.com", status="active")
    assert clients_store.update_client_deployment(
        "hook@example.com", tier="basic", memory_mb=512,
        volume_gb=2, fly_app="kucatoo-hook") is True
    row = clients_store.find_client("hook@example.com")
    assert row["tier"] == "basic"
    assert row["fly_app"] == "kucatoo-hook"
    # Also by customer id (the Stripe-webhook path).
    _seed_client()
    assert clients_store.update_client_deployment(
        CUSTOMER, tier="plus", memory_mb=1024) is True
    assert clients_store.get_client(CUSTOMER)["tier"] == "plus"
    assert clients_store.update_client_deployment("ghost@nowhere",
                                                  tier="basic") is False


def test_deletion_schedule_cancel_and_due_listing():
    _seed_client()
    past = "2026-01-01T00:00:00Z"
    assert clients_store.schedule_deletion(CUSTOMER, past) is True
    row = clients_store.get_client(CUSTOMER)
    assert row["status"] == "pending_deletion"
    assert row["deletion_scheduled_at"] == past
    assert any(r["stripe_customer_id"] == CUSTOMER
               for r in clients_store.list_deletions_due())
    assert clients_store.cancel_deletion(CUSTOMER) is True
    assert clients_store.get_client(CUSTOMER)["status"] == "active"
    assert clients_store.get_client(CUSTOMER)["deletion_scheduled_at"] is None
    assert clients_store.list_deletions_due() == []
    assert clients_store.set_client_status(CUSTOMER, "terminated") is True
    assert clients_store.get_client(CUSTOMER)["status"] == "terminated"
