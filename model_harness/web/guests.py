"""
Guest tokens — shareable, expiring, capped trial access (the marketing demo
link). A guest token grants the ``guest`` role: a private sandbox directory
(``<workspace>/guests/<token-prefix>/``), the cheapest models, no vision/video,
and hard limits on queries and LLM tokens.

Storage is SQLite at ``<DATA_DIR>/guests.db`` — one table, no ORM, same
fail-open log discipline as the other stores. Tokens are 32-byte urlsafe
random strings; lookup is a primary-key exact match (no enumeration possible).
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS guest_tokens (
    token TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    max_queries INTEGER NOT NULL,
    max_tokens INTEGER NOT NULL,
    queries_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0
);
"""

_DB_PATH: Path | None = None


def set_db_path(data_dir: Path | None) -> None:
    """Point the store at ``<data_dir>/guests.db`` (called once per app)."""
    global _DB_PATH
    _DB_PATH = Path(data_dir) / "guests.db" if data_dir else None


def _db_file() -> Path:
    if _DB_PATH is not None:
        return _DB_PATH
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or "data"
    ) / "guests.db"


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


def _row_to_dict(row) -> dict:
    return dict(row) if row else None


def _defaults() -> tuple[int, int, int]:
    def _int(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name, default))
        except ValueError:
            return default
    return (
        _int("GUEST_DEFAULT_DAYS", 2),
        _int("GUEST_DEFAULT_QUERIES", 10),
        _int("GUEST_DEFAULT_TOKENS", 50_000),
    )


def create(label: str = "", *, days: int | None = None,
           max_queries: int | None = None, max_tokens: int | None = None) -> dict:
    """Mint a guest token. Returns the full record including the token."""
    d_days, d_queries, d_tokens = _defaults()
    days = days if days is not None else d_days
    max_queries = max_queries if max_queries is not None else d_queries
    max_tokens = max_tokens if max_tokens is not None else d_tokens
    token = secrets.token_urlsafe(32)
    created = _utcnow()
    expires = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + days * 86400))
    with _connect() as db:
        db.execute(
            "INSERT INTO guest_tokens (token, label, created_at, expires_at,"
            " max_queries, max_tokens) VALUES (?,?,?,?,?,?)",
            (token, label, created, expires, max_queries, max_tokens),
        )
    return lookup(token, include_invalid=True)


def lookup(token: str, *, include_invalid: bool = False) -> dict | None:
    """The guest record for ``token``, or None.

    None means: unknown token — or, unless ``include_invalid``, revoked or
    expired. The record itself never means access is allowed without the
    quota checks (``within_quota``).
    """
    if not token:
        return None
    with _connect() as db:
        row = db.execute(
            "SELECT * FROM guest_tokens WHERE token = ?", (token,)).fetchone()
    if row is None:
        return None
    record = _row_to_dict(row)
    if include_invalid:
        return record
    if record["revoked"]:
        return None
    if record["expires_at"] <= _utcnow():
        return None
    return record


def within_quota(record: dict) -> bool:
    """True while the guest has queries and LLM tokens left."""
    return (record["queries_used"] < record["max_queries"]
            and record["tokens_used"] < record["max_tokens"])


def record_query(token: str) -> None:
    """Increment the query counter (called once per accepted /api/query)."""
    with _connect() as db:
        db.execute(
            "UPDATE guest_tokens SET queries_used = queries_used + 1"
            " WHERE token = ?", (token,))


def record_tokens(token: str, n: int) -> None:
    """Add ``n`` LLM tokens to the usage counter (called at stream done)."""
    if n <= 0:
        return
    with _connect() as db:
        db.execute(
            "UPDATE guest_tokens SET tokens_used = tokens_used + ?"
            " WHERE token = ?", (n, token))


def usage(token: str) -> dict | None:
    """Usage summary for UI display (None for unknown/invalid tokens)."""
    record = lookup(token)
    if record is None:
        return None
    return {
        "label": record["label"],
        "expires_at": record["expires_at"],
        "queries_used": record["queries_used"],
        "max_queries": record["max_queries"],
        "tokens_used": record["tokens_used"],
        "max_tokens": record["max_tokens"],
    }


def list_all() -> list[dict]:
    """All guest tokens (owner view), newest first, with computed status."""
    with _connect() as db:
        rows = db.execute(
            "SELECT * FROM guest_tokens ORDER BY created_at DESC").fetchall()
    now = _utcnow()
    out = []
    for row in rows:
        record = _row_to_dict(row)
        record["expired"] = record["expires_at"] <= now
        out.append(record)
    return out


def revoke(token: str) -> bool:
    """Revoke a guest token (idempotent). True when a row was updated."""
    with _connect() as db:
        cur = db.execute(
            "UPDATE guest_tokens SET revoked = 1 WHERE token = ? AND revoked = 0",
            (token,))
    return cur.rowcount > 0


def guest_models() -> list[str]:
    """Models guests may use (``GUEST_MODELS`` env, comma-separated).

    Defaults to the cheapest tiers. The first entry is the guest default.
    """
    raw = os.environ.get("GUEST_MODELS", "deepseek-v4-flash,glm-5.2")
    return [m.strip() for m in raw.split(",") if m.strip()]
