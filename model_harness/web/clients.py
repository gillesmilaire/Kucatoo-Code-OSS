"""
Clients store — Stripe subscription state mapped to hosted client
deployments (fly.io subdomain/app, assigned later).

Storage is SQLite at ``<DATA_DIR>/clients.db`` — two tables (``clients``
plus the hosted-trial ``trial_usage``), no ORM, same
fail-open log discipline as the other stores (guests.py): any sqlite error
is logged and the caller gets None/[]/False instead of an exception — a
billing hiccup must never take the app down.
"""

from __future__ import annotations

import calendar
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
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
CREATE TABLE IF NOT EXISTS trial_usage (
    clerk_user_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    queries_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0
);
"""

# Hosted trial limits (shared-key DeepSeek Flash trial for signed-in Clerk
# users without an active subscription). Defaults; overridable via env.
TRIAL_MAX_QUERIES = 5
TRIAL_MAX_TOKENS = 50_000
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


@contextmanager
def _connect():
    path = _db_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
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


# ── Hosted trial limits (shared-key DeepSeek Flash trial) ───────────────
# A signed-in Clerk user WITHOUT an active subscription gets the trial
# model on the operator's shared key, capped at TRIAL_MAX_QUERIES queries
# OR TRIAL_MAX_TOKENS tokens, whichever first, expiring TRIAL_WINDOW_HOURS
# after the first query. Off unless TRIAL_LIMITS_ENABLED is truthy.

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
        "max_tokens": _int_env("TRIAL_MAX_TOKENS", TRIAL_MAX_TOKENS),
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
    """True while the trial user has queries/tokens/time left."""
    if rec is None:
        return False
    limits = trial_limits()
    if rec["queries_used"] >= limits["max_queries"]:
        return False
    if rec["tokens_used"] >= limits["max_tokens"]:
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


def record_trial_tokens(clerk_user_id: str, n: int) -> None:
    """Add ``n`` LLM tokens to the usage counter (called at stream done)."""
    if not clerk_user_id or n <= 0:
        return
    try:
        with _connect() as db:
            db.execute(
                "UPDATE trial_usage SET tokens_used = tokens_used + ?"
                " WHERE clerk_user_id = ?", (n, clerk_user_id))
    except sqlite3.Error as exc:
        logger.warning("clients store trial tokens failed: %s", exc)


def trial_status(clerk_user_id: str) -> dict | None:
    """Usage summary for UI display (None for unknown users)."""
    rec = trial_record(clerk_user_id)
    if rec is None:
        return None
    limits = trial_limits()
    return {
        "queries_used": rec["queries_used"],
        "max_queries": limits["max_queries"],
        "tokens_used": rec["tokens_used"],
        "max_tokens": limits["max_tokens"],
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
