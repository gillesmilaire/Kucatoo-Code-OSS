"""
Medium-Term Memory (MTM) — SQLite + embeddings (Phase 4).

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

from model_harness.memory.store_base import MemoryStore
import json
import logging
import sqlite3
from datetime import datetime
from model_harness.memory.embedding import EmbeddingProvider
from typing import Optional

from model_harness.memory.base import MemoryStore
from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    cosine_similarity,
    estimate_tokens,
)
from model_harness.memory.embeddings import EmbeddingProvider

logger = logging.getLogger(__name__)


class MTMStore(MemoryStore):
    """Medium-term memory: SQLite with embedding-based retrieval.

    Args:
        db_path: Path to the SQLite database file.
        embedding_provider: Optional pre-configured embedder.
        embedding_dim: Dimension of the embedding vectors (default 384).
    """

    def __init__(
        self,
        db_path: str = "data/memory/mtm.db",
        embedding_provider: Optional[EmbeddingProvider] = None,
        embedding_dim: int = 384,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding_dim = embedding_dim
        self.embedder = embedding_provider
        self._init_db()

    def _init_db(self) -> None:
        """Initialize the SQLite schema."""
        conn = sqlite3.connect(str(self.db_path))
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
                access_count  INTEGER DEFAULT 0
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
        conn.commit()
        conn.close()
        logger.info("MTMStore initialized at %s", self.db_path)

    def _get_conn(self) -> sqlite3.Connection:
        """Get a fresh SQLite connection."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    # ──────────────────────────────────────────────────────────────
    # Core interface
    # ──────────────────────────────────────────────────────────────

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

        conn = self._get_conn()
        conn.execute(
            """
            INSERT OR REPLACE INTO memories
                (id, content, metadata, timestamp, importance,
                 embedding, agent_id, session_id, user_id, access_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            ),
        )
        conn.commit()
        conn.close()
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID (AC-4.6)."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (item_id,)
        ).fetchone()
        conn.close()
        if not row:
            return None
        return self._row_to_item(row)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search MTM with embedding similarity or text fallback.

        - With text + embedder: semantic search via cosine similarity (AC-4.7)
        - Without text: metadata-filtered recent items
        - Fallback: LIKE-based text search
        """
        conditions: list[str] = ["1=1"]
        params: list = []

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
                conn = self._get_conn()
                rows = conn.execute(
                    f"SELECT * FROM memories WHERE {where_clause}",
                    params,
                ).fetchall()
                conn.close()

                scored: list[tuple[float, MemoryItem]] = []
                for row in rows:
                    item = self._row_to_item(row)
                    if item.embedding:
                        sim = cosine_similarity(query_emb, item.embedding)
                        scored.append((sim, item))

                scored.sort(key=lambda x: x[0], reverse=True)
                return [item for _, item in scored[: query.top_k]]

            except Exception as e:
                logger.warning(
                    "MTM semantic search failed, falling back to LIKE: %s", e
                )

        # Text search fallback (LIKE-based)
        conn = self._get_conn()
        if query.text:
            cursor = conn.execute(
                f"""
                SELECT * FROM memories
                WHERE {where_clause}
                  AND content LIKE ?
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                params + [f"%{query.text}%", query.top_k],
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
        conn.close()
        return [self._row_to_item(row) for row in rows]

    async def update(self, item_id: str, updates: dict) -> bool:
        """Update a memory item's fields (AC-4.10: persists across restarts)."""
        set_clauses: list[str] = []
        params: list = []

        for key, value in updates.items():
            if key in (
                "content",
                "importance",
                "agent_id",
                "session_id",
                "user_id",
                "access_count",
            ):
                set_clauses.append(f"{key} = ?")
                params.append(value)
            elif key == "metadata":
                set_clauses.append("metadata = ?")
                params.append(json.dumps(value))
            elif key == "embedding":
                set_clauses.append("embedding = ?")
                params.append(json.dumps(value) if value else None)

        if not set_clauses:
            return False

        set_clause = ", ".join(set_clauses)
        conn = self._get_conn()
        cursor = conn.execute(
            f"UPDATE memories SET {set_clause} WHERE id = ?",
            params + [item_id],
        )
        conn.commit()
        affected = cursor.rowcount > 0
        conn.close()
        return affected

    async def delete(self, item_id: str) -> bool:
        conn = self._get_conn()
        cursor = conn.execute(
            "DELETE FROM memories WHERE id = ?", (item_id,)
        )
        conn.commit()
        affected = cursor.rowcount > 0
        conn.close()
        return affected

    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        conn = self._get_conn()
        if agent_id:
            conn.execute(
                "DELETE FROM memories WHERE agent_id = ?", (agent_id,)
            )
        elif session_id:
            conn.execute(
                "DELETE FROM memories WHERE session_id = ?", (session_id,)
            )
        else:
            conn.execute("DELETE FROM memories")
        conn.commit()
        conn.close()

    @property
    def count(self) -> int:
        """Return total number of stored memories."""
        conn = self._get_conn()
        row = conn.execute("SELECT COUNT(*) as c FROM memories").fetchone()
        conn.close()
        return row["c"] if row else 0

    # ──────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────

    def _row_to_item(self, row: sqlite3.Row) -> MemoryItem:
        """Convert a database row to a MemoryItem."""
        embedding_raw = row["embedding"] if "embedding" in row.keys() else None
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

        metadata_raw = row["metadata"] if "metadata" in row.keys() else "{}"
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
            access_count=row["access_count"] if "access_count" in row.keys() else 0,
        )
