"""
Medium-Term Memory (MTM) - SQLite + embeddings (Phase 4).

Persists across agent runs within a session (e.g., day-long coding session).
Uses cosine similarity on embeddings for semantic retrieval.

Design:
  - SQLite for durable persistence (AC-4.10: survives process restarts)
  - Embedding-based semantic search (AC-4.7: precision@5 > 85%)
  - Time-range filtering (AC-4.8)
  - Agent isolation (AC-4.9: agent_id filtering)
  - Fallback to LIKE-based text search if embeddings fail
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from model_harness.memory.store_base import MemoryStore
from model_harness.memory.dtos import (
    ADMISSION_COMMITTED,
    DEFAULT_MIN_SIMILARITY,
    MemoryItem,
    MemoryQuery,
    cosine_similarity,
)
from model_harness.memory.embeddings import EmbeddingProvider

logger = logging.getLogger(__name__)


class MTMStore(MemoryStore):
    """Medium-term memory: SQLite with embedding-based retrieval.

    Args:
        db_path: Path to the SQLite database file.
        embedding_provider: Optional pre-configured embedder.
        embedding_dim: Dimension of the embedding vectors (default 384).
        semantic_candidate_limit: Max rows loaded into Python for cosine
            scoring during semantic search (pre-filter via SQL LIMIT on
            most recent rows). Bounds memory usage on large stores.
        min_similarity: Minimum cosine similarity for a semantic hit to be
            returned; lower-scoring results are dropped so unrelated queries
            can validly return no memories.
    """

    def __init__(
        self,
        db_path: str = "data/memory/mtm.db",
        embedding_provider: Optional[EmbeddingProvider] = None,
        embedding_dim: int = 384,
        semantic_candidate_limit: int = 500,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding_dim = embedding_dim
        self.embedder = embedding_provider
        self.semantic_candidate_limit = semantic_candidate_limit
        self.min_similarity = min_similarity
        self._init_db()

    def _init_db(self) -> None:
        """Initialize the SQLite schema."""
        with contextlib.closing(sqlite3.connect(str(self.db_path))) as conn:
            # WAL journal + a busy timeout make concurrent reads safe and
            # avoid "database is locked" under modest parallelism.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id            TEXT PRIMARY KEY,
                    content       TEXT NOT NULL,
                    metadata      TEXT DEFAULT '{}',
                    timestamp     TEXT NOT NULL,
                    importance    REAL DEFAULT 0.5,
                    embedding     TEXT,
                    agent_id      TEXT DEFAULT '',
                    session_id    TEXT DEFAULT '',
                    user_id       TEXT DEFAULT '',
                    access_count  INTEGER DEFAULT 0,
                    admission     TEXT DEFAULT 'committed'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mtm_agent ON memories(agent_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mtm_session ON memories(session_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mtm_timestamp ON memories(timestamp)"
            )
            # Migration for pre-admission databases: add the column with a
            # 'committed' default so every existing row stays committed.
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
            if "admission" not in cols:
                conn.execute(
                    "ALTER TABLE memories "
                    "ADD COLUMN admission TEXT DEFAULT 'committed'"
                )
            conn.commit()
        logger.info("MTMStore initialized at %s", self.db_path)

    def _get_conn(self) -> sqlite3.Connection:
        """Get a fresh SQLite connection.

        Callers are responsible for closing it; prefer :meth:`_conn` (a
        context manager) for new code. Retained for compatibility.
        """
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextlib.contextmanager
    def _conn(self):
        """Context-managed SQLite connection (always closes on exit).

        Use as ``with self._conn() as conn: ...`` to guarantee the
        connection is released even if an exception occurs (H6).
        """
        conn = self._get_conn()
        try:
            yield conn
        finally:
            conn.close()

    async def _run_sync(self, func, /, *args: Any, **kwargs: Any) -> Any:
        """Run a blocking DB operation off the event loop (H6).

        SQLite calls are synchronous; running them directly inside an
        ``async def`` method blocks the entire event loop. This helper
        offloads them to a worker thread via :func:`asyncio.to_thread`.
        """
        return await asyncio.to_thread(func, *args, **kwargs)

    # ------------------------------------------------------------------ #
    # Core interface
    # ------------------------------------------------------------------ #

    async def write(self, item: MemoryItem) -> str:
        """Store a memory item with embedding.

        Generates an embedding if the item doesn't have one (AC-4.10).
        """
        # Generate embedding if missing
        if not item.embedding and self.embedder:
            try:
                item.embedding = await self.embedder.embed(item.content)
            except Exception as e:
                logger.warning("MTM embedding generation failed: %s", e)
                item.embedding = None

        embedding_json = (
            json.dumps(item.embedding) if item.embedding else None
        )

        def _write() -> str:
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO memories
                        (id, content, metadata, timestamp, importance,
                         embedding, agent_id, session_id, user_id, access_count,
                         admission)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        item.content,
                        json.dumps(item.metadata),
                        item.timestamp.isoformat(),
                        item.importance,
                        embedding_json,
                        item.agent_id,
                        item.session_id,
                        item.user_id,
                        item.access_count,
                        item.admission,
                    ),
                )
                conn.commit()
            return item.id

        return await self._run_sync(_write)

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID (AC-4.6)."""
        def _read() -> Optional[MemoryItem]:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT * FROM memories WHERE id = ?", (item_id,)
                ).fetchone()
            if not row:
                return None
            return self._row_to_item(row)

        return await self._run_sync(_read)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search MTM with embedding similarity or text fallback.

        - With text + embedder: semantic search via cosine similarity (AC-4.7)
        - Without text: metadata-filtered recent items
        - Fallback: LIKE-based text search
        - Admission gating: candidate memories are excluded unless
          ``query.include_candidates`` is True (admin views).
        """
        conditions: list[str] = ["1=1"]
        params: list = []

        if not getattr(query, "include_candidates", False):
            conditions.append("COALESCE(admission, 'committed') = 'committed'")

        if query.agent_id:
            conditions.append("agent_id = ?")
            params.append(query.agent_id)
        if query.session_id:
            conditions.append("session_id = ?")
            params.append(query.session_id)
        if query.user_id:
            conditions.append("user_id = ?")
            params.append(query.user_id)
        if query.min_importance > 0:
            conditions.append("importance >= ?")
            params.append(query.min_importance)
        if query.start_time:
            conditions.append("timestamp >= ?")
            params.append(query.start_time.isoformat())
        if query.end_time:
            conditions.append("timestamp <= ?")
            params.append(query.end_time.isoformat())

        where_clause = " AND ".join(conditions)

        # If we have a text query and an embedder, use semantic search
        if query.text and self.embedder:
            try:
                query_emb = await self.embedder.embed(query.text)

                # Pre-filter in SQL: only rows WITH an embedding, capped to
                # the most recent ``semantic_candidate_limit`` candidates,
                # so Python never loads the whole matching set. (If the
                # limit is smaller than top_k, fewer results are returned.)
                candidate_cap = self.semantic_candidate_limit

                def _fetch_semantic() -> list[MemoryItem]:
                    with self._conn() as conn:
                        rows = conn.execute(
                            f"""
                            SELECT * FROM memories
                            WHERE {where_clause}
                              AND embedding IS NOT NULL
                            ORDER BY timestamp DESC
                            LIMIT ?
                            """,
                            params + [candidate_cap],
                        ).fetchall()
                    return [self._row_to_item(r) for r in rows]

                items = await self._run_sync(_fetch_semantic)
                scored: list[tuple[float, MemoryItem]] = []
                for item in items:
                    if item.embedding:
                        sim = cosine_similarity(query_emb, item.embedding)
                        if sim >= self.min_similarity:
                            scored.append((sim, item))

                scored.sort(key=lambda x: x[0], reverse=True)
                # Attach the similarity so MemoryManager.recall can rerank
                # across tiers (transient field; not persisted).
                top = scored[: query.top_k]
                for sim, item in top:
                    item.score = sim
                return [item for _, item in top]

            except Exception as e:
                logger.warning(
                    "MTM semantic search failed, falling back to LIKE: %s", e
                )

        # Text search fallback (LIKE-based)
        text_filter = query.text

        def _fetch_like() -> list[MemoryItem]:
            with self._conn() as conn:
                if text_filter:
                    cursor = conn.execute(
                        f"""
                        SELECT * FROM memories
                        WHERE {where_clause}
                          AND content LIKE ?
                        ORDER BY timestamp DESC
                        LIMIT ?
                        """,
                        params + [f"%{text_filter}%", query.top_k],
                    )
                else:
                    cursor = conn.execute(
                        f"""
                        SELECT * FROM memories
                        WHERE {where_clause}
                        ORDER BY importance DESC, timestamp DESC
                        LIMIT ?
                        """,
                        params + [query.top_k],
                    )
                rows = cursor.fetchall()
            return [self._row_to_item(row) for row in rows]

        return await self._run_sync(_fetch_like)

    async def update(self, item_id: str, updates: dict) -> bool:
        """Update a memory item's fields (AC-4.10: persists across restarts).

        If ``content`` is updated and an embedder is configured, the
        embedding is regenerated so semantic search returns fresh vectors
        (M3: previously the stale embedding was kept).
        """
        set_clauses: list[str] = []
        params: list = []
        content_changed = False

        for key, value in updates.items():
            if key in (
                "content",
                "importance",
                "agent_id",
                "session_id",
                "user_id",
                "access_count",
                "admission",
            ):
                set_clauses.append(f"{key} = ?")
                params.append(value)
                if key == "content":
                    content_changed = True
            elif key == "metadata":
                set_clauses.append("metadata = ?")
                params.append(json.dumps(value))
            elif key == "embedding":
                set_clauses.append("embedding = ?")
                params.append(json.dumps(value) if value else None)

        if not set_clauses:
            return False

        # M3: regenerate the embedding when content changes and the caller
        # did not explicitly supply a new embedding.
        if content_changed and self.embedder and "embedding" not in updates:
            try:
                new_emb = await self.embedder.embed(str(updates["content"]))
                set_clauses.append("embedding = ?")
                params.append(json.dumps(new_emb))
            except Exception as e:
                logger.warning("MTM re-embed on update failed: %s", e)

        set_clause = ", ".join(set_clauses)

        def _update() -> bool:
            with self._conn() as conn:
                cursor = conn.execute(
                    f"UPDATE memories SET {set_clause} WHERE id = ?",
                    params + [item_id],
                )
                conn.commit()
                return cursor.rowcount > 0

        return await self._run_sync(_update)

    async def delete(self, item_id: str) -> bool:
        def _delete() -> bool:
            with self._conn() as conn:
                cursor = conn.execute(
                    "DELETE FROM memories WHERE id = ?", (item_id,)
                )
                conn.commit()
                return cursor.rowcount > 0

        return await self._run_sync(_delete)

    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        def _clear() -> None:
            with self._conn() as conn:
                if agent_id:
                    conn.execute(
                        "DELETE FROM memories WHERE agent_id = ?", (agent_id,)
                    )
                elif session_id:
                    conn.execute(
                        "DELETE FROM memories WHERE session_id = ?",
                        (session_id,),
                    )
                else:
                    conn.execute("DELETE FROM memories")
                conn.commit()

        await self._run_sync(_clear)

    @property
    def count(self) -> int:
        """Return total number of stored memories."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) as c FROM memories"
            ).fetchone()
        return row["c"] if row else 0

    async def list_candidates(self) -> list[MemoryItem]:
        """Return all uncommitted (candidate) memories, most recent first.

        Admin-only view: candidates are invisible to normal search/recall
        until committed.
        """
        def _fetch() -> list[MemoryItem]:
            with self._conn() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE COALESCE(admission, 'committed') != 'committed'
                    ORDER BY timestamp DESC
                    """
                ).fetchall()
            return [self._row_to_item(r) for r in rows]

        return await self._run_sync(_fetch)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _row_to_item(self, row: sqlite3.Row) -> MemoryItem:
        """Convert a database row to a MemoryItem."""
        keys = row.keys()
        embedding_raw = row["embedding"] if "embedding" in keys else None
        embedding = None
        if embedding_raw:
            try:
                embedding = json.loads(embedding_raw)
            except (json.JSONDecodeError, TypeError):
                embedding = None

        ts_raw = row["timestamp"]
        try:
            timestamp = datetime.fromisoformat(ts_raw)
        except (ValueError, TypeError):
            timestamp = datetime.now()

        metadata_raw = row["metadata"] if "metadata" in keys else "{}"
        try:
            metadata = json.loads(metadata_raw) if metadata_raw else {}
        except (json.JSONDecodeError, TypeError):
            metadata = {}

        return MemoryItem(
            id=row["id"],
            content=row["content"],
            metadata=metadata,
            timestamp=timestamp,
            importance=row["importance"],
            embedding=embedding,
            agent_id=row["agent_id"],
            session_id=row["session_id"],
            user_id=row["user_id"],
            access_count=row["access_count"] if "access_count" in keys else 0,
            # Legacy rows (pre-admission or NULL) deserialize as committed.
            admission=(
                (row["admission"] or ADMISSION_COMMITTED)
                if "admission" in keys
                else ADMISSION_COMMITTED
            ),
        )
