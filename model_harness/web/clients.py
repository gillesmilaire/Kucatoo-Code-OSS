"""
Clients store — Stripe subscription state mapped to hosted client
deployments (fly.io subdomain/app, assigned later).

Storage is SQLite at ``<DATA_DIR>/clients.db`` — one table, no ORM, same
fail-open log discipline as the other stores (guests.py): any sqlite error
is logged and the caller gets None/[]/False instead of an exception — a
billing hiccup must never take the app down.
"""

from __future__ import annotations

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
"""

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
