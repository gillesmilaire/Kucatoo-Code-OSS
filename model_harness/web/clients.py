"""
Clients store — Stripe subscription state mapped to hosted client
deployments (fly.io subdomain/app, assigned later).

Storage is SQLite at ``<DATA_DIR>/clients.db`` — four tables:
``clients`` (subscription + deployment/tier fields), ``trial_usage``
(hosted-trial query/token counters), ``subscriber_keys`` (BYOK provider
keys) and ``deployment_events`` (audit trail for deploys, tier changes
and terminations). No ORM, same fail-open log discipline as the other
stores (guests.py): any sqlite error is logged and the caller gets
None/[]/False instead of an exception — a billing hiccup must never take
the app down.
"""

from __future__ import annotations

import calendar
import logging
import os
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clerk_user_id TEXT,
    email TEXT,
    stripe_customer_id TEXT,
    stripe_subscription_id TEXT UNIQUE,
    price_id TEXT,
    status TEXT,
    subdomain TEXT,
    fly_app TEXT,
    tier TEXT,
    vm_size TEXT,
    memory_mb INTEGER,
    volume_gb INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_usage (
    clerk_user_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    queries_used INTEGER NOT NULL DEFAULT 0,
    credits_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS subscriber_keys (
    clerk_user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    api_key TEXT NOT NULL,
    base_url TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (clerk_user_id, provider)
);
CREATE TABLE IF NOT EXISTS deployment_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER,
    fly_app TEXT,
    event_type TEXT NOT NULL,
    operator TEXT,
    reason TEXT,
    detail TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tier_config (
    tier TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    price_id TEXT,
    memory_mb INTEGER,
    volume_gb INTEGER,
    image_tag TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subscriber_usage (
    clerk_user_id TEXT NOT NULL,
    month TEXT NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (clerk_user_id, month)
);
CREATE TABLE IF NOT EXISTS subscriber_egress (
    clerk_user_id TEXT NOT NULL,
    month TEXT NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (clerk_user_id, month)
);
"""

# Column additions for databases created before the hosting-tiers schema.
# SQLite has no ADD COLUMN IF NOT EXISTS, so _migrate() checks
# PRAGMA table_info on every connect and applies whatever is missing
# (CREATE TABLE IF NOT EXISTS above never alters an existing table).
_CLIENTS_EXTRA_COLUMNS = (
    ("tier", "TEXT"),
    ("vm_size", "TEXT"),
    ("memory_mb", "INTEGER"),
    ("volume_gb", "INTEGER"),
    ("deletion_scheduled_at", "TEXT"),
    ("bandwidth", "TEXT"),
    ("slug", "TEXT"),
    ("custom_domain", "TEXT"),
    ("custom_domain_status", "TEXT"),
    ("display_name", "TEXT"),
    ("dns_record_id", "TEXT"),
    ("region", "TEXT"),
)

#: trial_usage column added when trials moved to credit metering
#: (2026-08-16) — databases created before that have ``tokens_used`` only.
_TRIAL_EXTRA_COLUMNS = (
    ("credits_used", "INTEGER"),
)

# Hosted trial limits (shared-key DeepSeek Flash trial for signed-in Clerk
# users without an active subscription). Defaults; overridable via env.
# Credits: 1 credit = $0.01 of included model usage (matches the
# subscriber plan unit). 30 credits = $0.30 ≈ ~380k Flash tokens at the
# 2026-08-17 peak card.
TRIAL_MAX_QUERIES = 5
TRIAL_MAX_CREDITS = 30
TRIAL_WINDOW_HOURS = 48

_DB_PATH: Path | None = None


def set_db_path(data_dir) -> None:
    """Point the store at ``<data_dir>/clients.db`` (called once per app)."""
    global _DB_PATH
    _DB_PATH = Path(data_dir) / "clients.db" if data_dir else None


def _db_file() -> Path:
    if _DB_PATH is not None:
        return _DB_PATH
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or "data"
    ) / "clients.db"


def _utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _migrate(db) -> None:
    """Apply column additions missing from pre-hosting-tiers databases."""
    have = {row[1] for row in db.execute("PRAGMA table_info(clients)")}
    for name, coltype in _CLIENTS_EXTRA_COLUMNS:
        if name not in have:
            db.execute(f"ALTER TABLE clients ADD COLUMN {name} {coltype}")
    # trial_usage gained credits_used when trials moved to credit metering.
    trial_cols = {row[1] for row in db.execute("PRAGMA table_info(trial_usage)")}
    for name, coltype in _TRIAL_EXTRA_COLUMNS:
        if name not in trial_cols:
            db.execute(f"ALTER TABLE trial_usage ADD COLUMN {name} {coltype}")
    _migrate_clients_multi_instance(db)


# Full clients table shape for the multi-instance rebuild (base + migrated
# extras). One row per Stripe subscription; a customer may hold many.
_CLIENTS_MULTI_SCHEMA = """
CREATE TABLE clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clerk_user_id TEXT,
    email TEXT,
    stripe_customer_id TEXT,
    stripe_subscription_id TEXT UNIQUE,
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
    custom_domain_status TEXT,
    display_name TEXT,
    dns_record_id TEXT,
    region TEXT
)
"""

_CLIENTS_ALL_COLUMNS = (
    "id", "clerk_user_id", "email", "stripe_customer_id",
    "stripe_subscription_id", "price_id", "status", "subdomain", "fly_app",
    "tier", "vm_size", "memory_mb", "volume_gb", "created_at", "updated_at",
    "deletion_scheduled_at", "bandwidth", "slug", "custom_domain",
    "custom_domain_status", "display_name", "dns_record_id", "region",
)


def _migrate_clients_multi_instance(db) -> None:
    """Rebuild ``clients`` to drop the one-row-per-customer UNIQUE.

    SQLite can't ALTER TABLE ... DROP CONSTRAINT, so when the legacy
    ``stripe_customer_id`` unique autoindex is still present, rebuild the
    table (one row per ``stripe_subscription_id``). Runs after the column
    additions so every extra column already exists.
    """
    legacy = False
    for _seq, name, _unique, _origin, _partial in db.execute("PRAGMA index_list(clients)"):
        if name.startswith("sqlite_autoindex_clients"):
            cols = [r[2] for r in db.execute(f"PRAGMA index_info({name})")]
            if cols == ["stripe_customer_id"]:
                legacy = True
    if not legacy:
        return
    cols = ", ".join(_CLIENTS_ALL_COLUMNS)
    db.execute("ALTER TABLE clients RENAME TO clients_old")
    db.execute(_CLIENTS_MULTI_SCHEMA)
    db.execute(f"INSERT INTO clients ({cols}) SELECT {cols} FROM clients_old")
    db.execute("DROP TABLE clients_old")


def _seed_tier_config(db) -> None:
    """Seed ``tier_config`` rows from the code catalog (INSERT OR IGNORE).

    The catalog (model_harness/web/hosting_tiers.py) is the code truth for
    the VM shape; the DB row only carries the operator's ``enabled``
    switch (plus a snapshot of the shape and the price env at seed time).
    """
    from model_harness.web import hosting_tiers  # deferred import
    for spec in hosting_tiers.TIER_DEFAULTS:
        db.execute(
            "INSERT OR IGNORE INTO tier_config"
            " (tier, enabled, price_id, memory_mb, volume_gb, image_tag,"
            "  updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (spec["tier"], int(spec["enabled"]),
             os.environ.get(spec["price_env"]) or "",
             int(spec["memory_mb"]), int(spec["volume_gb"]),
             spec["image_tag"], _utcnow()))


@contextmanager
def _connect():
    path = _db_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        _migrate(db)
        _seed_tier_config(db)
        yield db
        db.commit()
    finally:
        db.close()


def upsert_from_subscription(
    *,
    stripe_customer_id: str,
    stripe_subscription_id: str | None = None,
    email: str | None = None,
    clerk_user_id: str | None = None,
    subdomain: str | None = None,
    price_id: str | None = None,
    status: str | None = None,
    fly_app: str | None = None,
) -> dict | None:
    """Insert or update the client row keyed on ``stripe_customer_id``.

    Non-None fields overwrite; None fields keep the stored value. Returns
    the resulting record, or None on failure (fail-open).
    """
    if not stripe_customer_id:
        return None
    now = _utcnow()
    fields = {
        "stripe_subscription_id": stripe_subscription_id,
        "email": email,
        "clerk_user_id": clerk_user_id,
        "subdomain": subdomain,
        "price_id": price_id,
        "status": status,
        "fly_app": fly_app,
    }
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT id FROM clients WHERE stripe_customer_id = ?",
                (stripe_customer_id,)).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO clients (clerk_user_id, email,"
                    " stripe_customer_id, stripe_subscription_id, price_id,"
                    " status, subdomain, fly_app, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (clerk_user_id, email, stripe_customer_id,
                     stripe_subscription_id, price_id, status, subdomain,
                     fly_app, now, now),
                )
            else:
                sets = ["updated_at = ?"]
                params: list = [now]
                for key, value in fields.items():
                    if value is not None:
                        sets.append(f"{key} = ?")
                        params.append(value)
                params.append(stripe_customer_id)
                db.execute(
                    f"UPDATE clients SET {', '.join(sets)}"
                    " WHERE stripe_customer_id = ?", params)
        return get_client(stripe_customer_id)
    except sqlite3.Error as exc:
        logger.warning("clients store upsert failed: %s", exc)
        return None


def set_status_by_customer(stripe_customer_id: str, status: str) -> bool:
    """Update ``status`` for a customer (subscription updated/deleted events)."""
    if not stripe_customer_id:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET status = ?, updated_at = ?"
                " WHERE stripe_customer_id = ?",
                (status, _utcnow(), stripe_customer_id))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store status update failed: %s", exc)
        return False


def get_client(stripe_customer_id: str) -> dict | None:
    """The client row for a Stripe customer id, or None."""
    if not stripe_customer_id:
        return None
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT * FROM clients WHERE stripe_customer_id = ?",
                (stripe_customer_id,)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store lookup failed: %s", exc)
        return None


def list_clients() -> list[dict]:
    """All clients (operator view), newest first."""
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT * FROM clients ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store list failed: %s", exc)
        return []


def list_clients_for(identifier: str) -> list[dict]:
    """All instance rows for a customer (matched by email/clerk/customer id).

    The customer-facing instances console uses this: one row per subscription.
    """
    identifier = (identifier or "").strip()
    if not identifier:
        return []
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT * FROM clients WHERE email = ? OR clerk_user_id = ?"
                " OR stripe_customer_id = ? ORDER BY created_at ASC",
                (identifier, identifier, identifier)).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store list-for failed: %s", exc)
        return []


# ── Deployment / tier fields ───────────────────────────────────────────
# The hosting tier chosen at deploy time (or changed by an up/downgrade)
# is persisted on the client row so billing proration and the Sites tab
# know the current VM shape. Paired with deployment_events below: every
# change is also recorded there with who/when/old→new.

def set_client_deployment(
    stripe_customer_id: str,
    *,
    tier: str | None = None,
    vm_size: str | None = None,
    memory_mb: int | None = None,
    volume_gb: int | None = None,
    subdomain: str | None = None,
    fly_app: str | None = None,
) -> bool:
    """Update the deployment fields for a client row (fail-open).

    Non-None fields overwrite; None fields keep the stored value (same
    semantics as ``upsert_from_subscription``). Returns True when a row
    was updated.
    """
    if not stripe_customer_id:
        return False
    fields = {
        "tier": tier,
        "vm_size": vm_size,
        "memory_mb": memory_mb,
        "volume_gb": volume_gb,
        "subdomain": subdomain,
        "fly_app": fly_app,
    }
    sets = ["updated_at = ?"]
    params: list = [_utcnow()]
    for key, value in fields.items():
        if value is not None:
            sets.append(f"{key} = ?")
            params.append(value)
    if len(sets) == 1:
        return False  # nothing to change
    try:
        with _connect() as db:
            params.append(stripe_customer_id)
            cur = db.execute(
                f"UPDATE clients SET {', '.join(sets)}"
                " WHERE stripe_customer_id = ?", params)
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store deployment update failed: %s", exc)
        return False


def update_client_deployment(identifier: str, **fields) -> bool:
    """Update deployment fields for a client matched by customer id, clerk
    id or email — hook-created rows may lack a Stripe customer id.
    Non-None fields overwrite; None keeps the stored value."""
    identifier = (identifier or "").strip()
    if not identifier:
        return False
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT id FROM clients WHERE stripe_customer_id = ?"
                " OR stripe_subscription_id = ? OR clerk_user_id = ?"
                " OR email = ? LIMIT 1",
                (identifier, identifier, identifier, identifier)).fetchone()
            if row is None:
                return False
            sets = ["updated_at = ?"]
            params: list = [_utcnow()]
            for key in ("tier", "vm_size", "memory_mb", "volume_gb",
                        "subdomain", "fly_app", "bandwidth", "slug",
                        "custom_domain", "custom_domain_status",
                        "dns_record_id", "region"):
                if key in fields and fields[key] is not None:
                    sets.append(f"{key} = ?")
                    params.append(fields[key])
            if len(sets) == 1:
                return False  # nothing to change
            params.append(row["id"])
            cur = db.execute(
                f"UPDATE clients SET {', '.join(sets)} WHERE id = ?", params)
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store deployment update failed: %s", exc)
        return False


# ── Deployment event audit trail ───────────────────────────────────────
# Deploys, tier changes and terminations (including near-terminations)
# are appended here: operator identity, reason, and a free-form detail
# string — callers pass a JSON dump of old→new values, a backup URL, or
# an error message. Rows are never deleted: the clients row and its
# events are the billing/audit record even after a site is terminated.

def record_deployment_event(
    event_type: str,
    *,
    fly_app: str | None = None,
    client_id: int | None = None,
    operator: str | None = None,
    reason: str | None = None,
    detail: str | None = None,
) -> bool:
    """Append an audit row to ``deployment_events`` (fail-open)."""
    if not event_type:
        return False
    try:
        with _connect() as db:
            db.execute(
                "INSERT INTO deployment_events"
                " (client_id, fly_app, event_type, operator, reason,"
                "  detail, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (client_id, fly_app, event_type, operator, reason, detail,
                 _utcnow()))
        return True
    except sqlite3.Error as exc:
        logger.warning("clients store event insert failed: %s", exc)
        return False


def list_deployment_events(
    fly_app: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """Audit rows, newest first; optionally filtered by ``fly_app``."""
    try:
        with _connect() as db:
            if fly_app:
                rows = db.execute(
                    "SELECT * FROM deployment_events WHERE fly_app = ?"
                    " ORDER BY id DESC LIMIT ?", (fly_app, limit)).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM deployment_events"
                    " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store event list failed: %s", exc)
        return []


# ── Hosted trial limits (shared-key DeepSeek Flash trial) ───────────────
# A signed-in Clerk user WITHOUT an active subscription gets the trial
# model on the operator's shared key, capped at TRIAL_MAX_QUERIES queries
# OR TRIAL_MAX_CREDITS credits (1 credit = $0.01), whichever first,
# expiring TRIAL_WINDOW_HOURS after the first query. Off unless
# TRIAL_LIMITS_ENABLED is truthy.

def trial_limits_enabled() -> bool:
    """True when the hosted trial caps are enforced (env, default off)."""
    return os.environ.get("TRIAL_LIMITS_ENABLED", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def trial_limits() -> dict:
    """The effective trial limits (env-overridable for testing/tuning)."""
    return {
        "max_queries": _int_env("TRIAL_MAX_QUERIES", TRIAL_MAX_QUERIES),
        "max_credits": _int_env("TRIAL_MAX_CREDITS", TRIAL_MAX_CREDITS),
        "window_hours": _int_env("TRIAL_WINDOW_HOURS", TRIAL_WINDOW_HOURS),
    }


def trial_record(clerk_user_id: str) -> dict | None:
    """Get-or-create the trial row (``started_at`` = first call)."""
    if not clerk_user_id:
        return None
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT * FROM trial_usage WHERE clerk_user_id = ?",
                (clerk_user_id,)).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO trial_usage (clerk_user_id, started_at)"
                    " VALUES (?,?)", (clerk_user_id, _utcnow()))
                row = db.execute(
                    "SELECT * FROM trial_usage WHERE clerk_user_id = ?",
                    (clerk_user_id,)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store trial record failed: %s", exc)
        return None


def trial_expires_at(rec: dict) -> str:
    """ISO expiry timestamp for a trial record (started_at + window)."""
    try:
        started = time.strptime(rec["started_at"], "%Y-%m-%dT%H:%M:%SZ")
        expires = calendar.timegm(started) + trial_limits()["window_hours"] * 3600
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires))
    except (KeyError, ValueError, OverflowError):
        return rec.get("started_at", "")


def trial_within_limits(rec: dict | None) -> bool:
    """True while the trial user has queries/credits/time left."""
    if rec is None:
        return False
    limits = trial_limits()
    if rec["queries_used"] >= limits["max_queries"]:
        return False
    if rec["credits_used"] >= limits["max_credits"]:
        return False
    return trial_expires_at(rec) > _utcnow()


def record_trial_query(clerk_user_id: str) -> None:
    """Increment the query counter (called once per accepted /api/query)."""
    if not clerk_user_id:
        return
    try:
        with _connect() as db:
            db.execute(
                "UPDATE trial_usage SET queries_used = queries_used + 1"
                " WHERE clerk_user_id = ?", (clerk_user_id,))
    except sqlite3.Error as exc:
        logger.warning("clients store trial query failed: %s", exc)


def record_trial_credits(clerk_user_id: str, cost_usd: float) -> None:
    """Add ``cost_usd`` converted to credits (1 credit = $0.01) to the
    trial's credit counter (called at stream done)."""
    credits = int(round(cost_usd * 100))
    if not clerk_user_id or credits <= 0:
        return
    try:
        with _connect() as db:
            db.execute(
                "UPDATE trial_usage SET credits_used = credits_used + ?"
                " WHERE clerk_user_id = ?", (credits, clerk_user_id))
    except sqlite3.Error as exc:
        logger.warning("clients store trial credits failed: %s", exc)


def trial_status(clerk_user_id: str) -> dict | None:
    """Usage summary for UI display (None for unknown users)."""
    rec = trial_record(clerk_user_id)
    if rec is None:
        return None
    limits = trial_limits()
    return {
        "queries_used": rec["queries_used"],
        "max_queries": limits["max_queries"],
        "credits_used": rec["credits_used"],
        "max_credits": limits["max_credits"],
        "started_at": rec["started_at"],
        "expires_at": trial_expires_at(rec),
        "within_limits": trial_within_limits(rec),
    }


def has_active_subscription(clerk_user_id: str) -> bool:
    """True when the user has an active/trialing subscription row."""
    if not clerk_user_id:
        return False
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT 1 FROM clients WHERE clerk_user_id = ?"
                " AND status IN ('active','trialing') LIMIT 1",
                (clerk_user_id,)).fetchone()
        return row is not None
    except sqlite3.Error as exc:
        logger.warning("clients store subscription check failed: %s", exc)
        return False


def find_client(identifier: str) -> dict | None:
    """A client row matched by Stripe customer id, clerk id or email."""
    identifier = (identifier or "").strip()
    if not identifier:
        return None
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT * FROM clients WHERE stripe_customer_id = ?"
                " OR stripe_subscription_id = ? OR clerk_user_id = ?"
                " OR email = ? LIMIT 1",
                (identifier, identifier, identifier, identifier)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store find failed: %s", exc)
        return None


def slug_exists(slug: str) -> bool:
    """True when a client already uses ``slug`` (app-name/subdomain uniqueness)."""
    slug = (slug or "").strip()
    if not slug:
        return False
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT 1 FROM clients WHERE slug = ? LIMIT 1", (slug,)).fetchone()
        return row is not None
    except sqlite3.Error as exc:
        logger.warning("clients store slug check failed: %s", exc)
        return False


def clear_client_domain(identifier: str) -> bool:
    """Clear ``custom_domain`` + ``custom_domain_status`` for a client."""
    identifier = (identifier or "").strip()
    if not identifier:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET custom_domain = NULL,"
                " custom_domain_status = 'none', updated_at = ?"
                " WHERE stripe_customer_id = ? OR stripe_subscription_id = ?"
                " OR clerk_user_id = ? OR email = ?",
                (_utcnow(), identifier, identifier, identifier, identifier))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store domain clear failed: %s", exc)
        return False


def domain_in_use(domain: str, exclude_identifier: str | None = None) -> bool:
    """True when another client already owns ``domain`` (case-insensitive)."""
    domain = (domain or "").strip().lower()
    if not domain:
        return False
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT stripe_customer_id, clerk_user_id, email"
                " FROM clients WHERE lower(custom_domain) = ?", (domain,)).fetchall()
        for row in rows:
            values = [row[k] for k in ("stripe_customer_id", "clerk_user_id", "email")]
            if exclude_identifier and exclude_identifier in values:
                continue
            if any(values):
                return True
        return False
    except sqlite3.Error as exc:
        logger.warning("clients store domain check failed: %s", exc)
        return False


# ── Display names (customer-meaningful instance labels) ────────────────
# One per instance, unique within a customer (case-insensitive), sanitized to
# a programmatically-safe charset, never blank (a memorable default word-pair
# is minted when the customer doesn't name it).

_DISPLAY_NAME_MAX = 60
_DISPLAY_NAME_OK_PUNCT = " -_.'&(),/#@+"

_ADJECTIVES = ("calm", "bright", "quiet", "swift", "bold", "clever", "cosmic",
               "gentle", "keen", "lucid", "merry", "nimble", "prudent",
               "radiant", "serene", "vivid")
_NOUNS = ("panda", "otter", "falcon", "lynx", "koala", "badger", "heron",
          "marlin", "gecko", "crane", "bison", "wren", "ibex", "dolphin",
          "gopher", "beaver")


def sanitize_display_name(raw) -> tuple[str | None, str | None]:
    """``(clean_name, error)`` — normalize + validate a customer display name.

    Control/format characters become spaces, whitespace collapses, length is
    capped, and the result may contain only letters/digits/space plus a small
    safe punctuation set — nothing hard to handle programmatically (no quotes,
    backslashes, brackets, colons, emoji, bidi/zero-width marks, …).
    """
    if not isinstance(raw, str):
        return None, "name must be a string"
    name = "".join(c if (c >= " " and c != "\x7f") else " " for c in raw)
    name = "".join(c for c in name if unicodedata.category(c) != "Cf")
    name = " ".join(name.split())
    if not name:
        return None, "name is empty"
    if len(name) > _DISPLAY_NAME_MAX:
        return None, f"name too long (max {_DISPLAY_NAME_MAX} characters)"
    for c in name:
        if c.isalnum() or c in _DISPLAY_NAME_OK_PUNCT:
            continue
        return None, f"character not allowed in name: {c!r}"
    return name, None


def display_name_taken(email: str, name: str,
                       exclude_sub_id: str | None = None) -> bool:
    """True when another instance of the same customer already uses ``name``
    (case-insensitive). Fails open (False) on storage errors."""
    email = (email or "").strip()
    name = (name or "").strip().lower()
    if not email or not name:
        return False
    try:
        with _connect() as db:
            q = ("SELECT 1 FROM clients WHERE email = ? AND"
                 " LOWER(COALESCE(display_name, '')) = ?")
            args: list = [email, name]
            if exclude_sub_id:
                q += " AND stripe_subscription_id != ?"
                args.append(exclude_sub_id)
            return db.execute(q, args).fetchone() is not None
    except sqlite3.Error as exc:
        logger.warning("clients store display-name taken check failed: %s", exc)
        return False


def _default_display_name(email: str) -> str:
    """A memorable default instance name, unique within the customer."""
    base = f"{secrets.choice(_ADJECTIVES)}-{secrets.choice(_NOUNS)}"
    if not display_name_taken(email, base):
        return base
    n = 2
    while display_name_taken(email, f"{base}-{n}"):
        n += 1
    return f"{base}-{n}"


def set_display_name(subscription_id: str, name: str) -> bool:
    """Rename one instance (matched by its subscription id)."""
    subscription_id = (subscription_id or "").strip()
    name = (name or "").strip()
    if not subscription_id or not name:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET display_name = ?, updated_at = ?"
                " WHERE stripe_subscription_id = ?",
                (name, _utcnow(), subscription_id))
            return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store display-name set failed: %s", exc)
        return False


def ensure_client(email: str, **fields) -> dict | None:
    """Find (or create) a client row — one per instance.

    Multi-instance: when ``stripe_subscription_id`` is supplied the row is
    matched/created by that subscription (each subscription = one instance).
    Otherwise fall back to matching by email (legacy single-instance path).
    Extra fields (status/price_id/…) apply on create. Returns the row, or
    None on failure (fail-open).
    """
    email = (email or "").strip()
    sub_id = (fields.get("stripe_subscription_id") or "").strip() or None
    if not email and not sub_id:
        return None
    # Resolve the display name BEFORE opening the write connection: the default
    # generator runs its own uniqueness query, which must not nest _connect().
    display_name = (fields.get("display_name") or "").strip() or None
    if display_name is None and email:
        display_name = _default_display_name(email)
    try:
        with _connect() as db:
            if sub_id:
                row = db.execute(
                    "SELECT * FROM clients WHERE stripe_subscription_id = ?",
                    (sub_id,)).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM clients WHERE email = ? LIMIT 1",
                    (email,)).fetchone()
            if row is None:
                now = _utcnow()
                db.execute(
                    "INSERT INTO clients (clerk_user_id, email,"
                    " stripe_customer_id, stripe_subscription_id, price_id,"
                    " status, subdomain, fly_app, tier, vm_size, memory_mb,"
                    " volume_gb, display_name, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fields.get("clerk_user_id"), email,
                     fields.get("stripe_customer_id"),
                     sub_id,
                     fields.get("price_id"),
                     fields.get("status") or "active",
                     fields.get("subdomain"), fields.get("fly_app"),
                     fields.get("tier"), fields.get("vm_size"),
                     fields.get("memory_mb"), fields.get("volume_gb"),
                     display_name,
                     now, now))
                if sub_id:
                    row = db.execute(
                        "SELECT * FROM clients WHERE stripe_subscription_id = ?",
                        (sub_id,)).fetchone()
                else:
                    row = db.execute(
                        "SELECT * FROM clients WHERE email = ? LIMIT 1",
                        (email,)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store ensure failed: %s", exc)
        return None


# ── Tier config (owner toggles, hosting plan §6) ────────────────────────
# tier_config rows are seeded from the hosting_tiers catalog on connect;
# the operator toggles `enabled` from Settings. Everything tier-shaped
# (deploy picker, checkout prices, upgrade targets) reads this table.

def list_tier_config() -> list[dict]:
    """All tier rows, catalog order (micro → pro)."""
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT * FROM tier_config ORDER BY tier").fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store tier config list failed: %s", exc)
        return []


def get_tier_config(tier: str) -> dict | None:
    """One tier row, or None (unknown tier / storage error — fail-open)."""
    if not tier:
        return None
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT * FROM tier_config WHERE tier = ?",
                (tier,)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store tier config lookup failed: %s", exc)
        return None


def set_tier_enabled(tier: str, enabled: bool) -> bool:
    """Flip a tier's ``enabled`` switch. False when the tier is unknown."""
    if not tier:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE tier_config SET enabled = ?, updated_at = ?"
                " WHERE tier = ?", (1 if enabled else 0, _utcnow(), tier))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store tier toggle failed: %s", exc)
        return False


# ── Termination lifecycle (hosting plan §4) ────────────────────────────
# Soft-delete: a terminated client goes status='pending_deletion' with a
# scheduled destroy time; the sweep destroys the app once the window has
# elapsed. The row is NEVER deleted — it stays the billing/audit record
# with status='terminated' after the final destroy.

PENDING_DELETION = "pending_deletion"
TERMINATED = "terminated"


def schedule_deletion(identifier: str, at_iso: str | None = None) -> bool:
    """Mark a client pending deletion with a scheduled destroy time
    (default now). Matched by customer id, clerk id or email."""
    identifier = (identifier or "").strip()
    if not identifier:
        return False
    at_iso = at_iso or _utcnow()
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET status = ?, deletion_scheduled_at = ?,"
                " updated_at = ? WHERE stripe_customer_id = ?"
                " OR stripe_subscription_id = ? OR clerk_user_id = ?"
                " OR email = ?",
                (PENDING_DELETION, at_iso, _utcnow(),
                 identifier, identifier, identifier, identifier))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store schedule deletion failed: %s", exc)
        return False


def cancel_deletion(identifier: str) -> bool:
    """Undo a pending deletion: restore ``active`` + clear the schedule."""
    identifier = (identifier or "").strip()
    if not identifier:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET status = 'active',"
                " deletion_scheduled_at = NULL, updated_at = ?"
                " WHERE stripe_customer_id = ? OR stripe_subscription_id = ?"
                " OR clerk_user_id = ? OR email = ?",
                (_utcnow(), identifier, identifier, identifier, identifier))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store cancel deletion failed: %s", exc)
        return False


def list_deletions_due(now_iso: str | None = None) -> list[dict]:
    """Pending deletions whose destroy time has passed, oldest first."""
    now_iso = now_iso or _utcnow()
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT * FROM clients WHERE status = ?"
                " AND deletion_scheduled_at IS NOT NULL"
                " AND deletion_scheduled_at <= ?"
                " ORDER BY deletion_scheduled_at ASC",
                (PENDING_DELETION, now_iso)).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store due deletions failed: %s", exc)
        return []


def set_client_status(identifier: str, status: str) -> bool:
    """Update ``status`` for a client matched by customer/clerk/email."""
    identifier = (identifier or "").strip()
    if not identifier or not status:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "UPDATE clients SET status = ?, updated_at = ?"
                " WHERE stripe_customer_id = ? OR stripe_subscription_id = ?"
                " OR clerk_user_id = ? OR email = ?",
                (status, _utcnow(), identifier, identifier, identifier, identifier))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store status set failed: %s", exc)
        return False


# ── Subscriber shared-key usage (dollar caps, pricing locked 2026-08-16) ─
# Paid customers drive the tier's shared models against the operator's
# key within a dollar budget per calendar month. Dollars, never tokens:
# provider price increases shrink the token allowance, not the operator's
# exposure (the grandfathered-price back-door). Enforced by
# model_harness/web/subscriber_limits.py + query_gates.py.

def _usage_month() -> str:
    return time.strftime("%Y-%m", time.gmtime())


def subscriber_usage(clerk_user_id: str) -> dict:
    """``{"month": "YYYY-MM", "cost_usd": float}`` (0 for unknown users)."""
    if not clerk_user_id:
        return {"month": _usage_month(), "cost_usd": 0.0}
    month = _usage_month()
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT cost_usd FROM subscriber_usage"
                " WHERE clerk_user_id = ? AND month = ?",
                (clerk_user_id, month)).fetchone()
        return {"month": month, "cost_usd": float(row["cost_usd"]) if row else 0.0}
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber usage failed: %s", exc)
        return {"month": month, "cost_usd": 0.0}


def record_subscriber_cost(clerk_user_id: str, cost_usd: float) -> None:
    """Add ``cost_usd`` to the user's current-month bucket (upsert)."""
    if not clerk_user_id or cost_usd <= 0:
        return
    try:
        with _connect() as db:
            db.execute(
                "INSERT INTO subscriber_usage (clerk_user_id, month, cost_usd)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT (clerk_user_id, month)"
                " DO UPDATE SET cost_usd = cost_usd + excluded.cost_usd",
                (clerk_user_id, _usage_month(), cost_usd))
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber cost failed: %s", exc)


def subscriber_egress_used(clerk_user_id: str) -> int:
    """Metered egress bytes for the current calendar month (0 if unknown)."""
    if not clerk_user_id:
        return 0
    month = _usage_month()
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT bytes FROM subscriber_egress"
                " WHERE clerk_user_id = ? AND month = ?",
                (clerk_user_id, month)).fetchone()
        return int(row["bytes"]) if row else 0
    except sqlite3.Error as exc:
        logger.warning("clients store egress read failed: %s", exc)
        return 0


def record_subscriber_egress(clerk_user_id: str, bytes_: int) -> None:
    """Add ``bytes_`` to the user's current-month egress bucket (upsert)."""
    if not clerk_user_id or bytes_ <= 0:
        return
    try:
        with _connect() as db:
            db.execute(
                "INSERT INTO subscriber_egress (clerk_user_id, month, bytes)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT (clerk_user_id, month)"
                " DO UPDATE SET bytes = bytes + excluded.bytes",
                (clerk_user_id, _usage_month(), int(bytes_)))
    except sqlite3.Error as exc:
        logger.warning("clients store egress record failed: %s", exc)


# ── Subscriber BYOK provider keys ───────────────────────────────────────
# Per-user provider API keys entered on the Settings page. NOTE: keys are
# stored in PLAINTEXT in clients.db — acceptable for this local/self-hosted
# stage; revisit (encryption at rest) before any multi-tenant hosting.
# Full keys are only ever returned by get_subscriber_key() (internal use);
# list_subscriber_keys() masks them down to a last-4 hint.

def set_subscriber_key(
    clerk_user_id: str,
    provider: str,
    api_key: str,
    base_url: str | None = None,
) -> bool:
    """Insert or replace the user's key for ``provider`` (fail-open)."""
    if not clerk_user_id or not provider or not api_key:
        return False
    try:
        with _connect() as db:
            db.execute(
                "INSERT INTO subscriber_keys"
                " (clerk_user_id, provider, api_key, base_url, updated_at)"
                " VALUES (?,?,?,?,?)"
                " ON CONFLICT (clerk_user_id, provider) DO UPDATE SET"
                " api_key = excluded.api_key,"
                " base_url = excluded.base_url,"
                " updated_at = excluded.updated_at",
                (clerk_user_id, provider, api_key, base_url or None, _utcnow()))
        return True
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber key save failed: %s", exc)
        return False


def delete_subscriber_key(clerk_user_id: str, provider: str) -> bool:
    """Remove the user's key for ``provider`` (fail-open)."""
    if not clerk_user_id or not provider:
        return False
    try:
        with _connect() as db:
            cur = db.execute(
                "DELETE FROM subscriber_keys"
                " WHERE clerk_user_id = ? AND provider = ?",
                (clerk_user_id, provider))
        return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber key delete failed: %s", exc)
        return False


def _mask_key(api_key: str) -> str:
    """A display hint for a stored key — last 4 chars only, never the key."""
    if not api_key:
        return ""
    return "…" + api_key[-4:] if len(api_key) > 4 else "…"


def list_subscriber_keys(clerk_user_id: str) -> list[dict]:
    """The user's stored keys, MASKED (``key_hint`` only) — safe for the API."""
    if not clerk_user_id:
        return []
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT provider, api_key, base_url, updated_at"
                " FROM subscriber_keys WHERE clerk_user_id = ?"
                " ORDER BY provider",
                (clerk_user_id,)).fetchall()
        return [{
            "provider": row["provider"],
            "base_url": row["base_url"],
            "key_hint": _mask_key(row["api_key"]),
            "updated_at": row["updated_at"],
        } for row in rows]
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber key list failed: %s", exc)
        return []


def get_subscriber_key(clerk_user_id: str, provider: str) -> dict | None:
    """The FULL stored row (plaintext api_key) — internal use only, never
    ship this to the browser."""
    if not clerk_user_id or not provider:
        return None
    try:
        with _connect() as db:
            row = db.execute(
                "SELECT provider, api_key, base_url, updated_at"
                " FROM subscriber_keys"
                " WHERE clerk_user_id = ? AND provider = ?",
                (clerk_user_id, provider)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber key lookup failed: %s", exc)
        return None


def get_subscriber_overrides(clerk_user_id: str) -> dict:
    """All of the user's keys as a ``{provider: {"api_key", "base_url"}}``
    map — internal use only (plaintext keys); feeds the request-scoped
    override contextvar in web/auth.py."""
    if not clerk_user_id:
        return {}
    try:
        with _connect() as db:
            rows = db.execute(
                "SELECT provider, api_key, base_url FROM subscriber_keys"
                " WHERE clerk_user_id = ?",
                (clerk_user_id,)).fetchall()
        return {
            row["provider"]: {
                "api_key": row["api_key"],
                "base_url": row["base_url"],
            } for row in rows
        }
    except sqlite3.Error as exc:
        logger.warning("clients store subscriber overrides failed: %s", exc)
        return {}
