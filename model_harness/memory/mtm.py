"""
MTM — Medium-Term Memory Store (Phase 4).

SQLite-backed persistent memory with embedding-based semantic retrieval.
Survives across agent runs within a session (e.g., a day-long coding session).
Uses cosine similarity on embeddings for semantic search.

Acceptance Criteria:
  - AC-4.6:  Write 1000 items, all retrievable via read(id) in < 5ms each
  - AC-4.7:  Semantic search returns relevant items (precision@5 > 85%)
  - AC-4.8:  Time-range filter works correctly
  - AC-4.9:  Agent isolation (agent_id filtering)
  - AC-4.10: Updates persist across process restarts (SQLite durability)
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    cosine_similarity,
)
from model_harness.memory.embedding import EmbeddingProvider
from model_harness.memory.store_base import MemoryStore

logger = logging.getLogger(__name__)


class MTMStore(MemoryStore):
    """Medium-term memory: SQLite with embedding-based retrieval.

    Persists across agent runs within a session.
    Uses cosine similarity on stored embeddings for semantic retrieval.

    Args:
        db_path:           Path to the SQLite database file.
        embedding_provider: EmbeddingProvider instance (injected or auto-created).
        embedding_dim:     Expected embedding dimensionality (for fallback).
    """

    def __init__(
        self,
        db_path: str = "memory/mtm.db",
        embedding_provider: Optional[EmbeddingProvider] = None,
        embedding_dim: int = 384,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding_dim = embedding_dim
        self.embedder = embedding_provider or EmbeddingProvider()
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        """Create tables and indexes if they don't exist."""
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                metadata TEXT DEFAULT '{}',
                timestamp TEXT NOT NULL,
                importance REAL DEFAULT 0.5,
                embedding BLOB,
                agent_id TEXT DEFAULT '',
                session_id TEXT DEFAULT '',
                user_id TEXT DEFAULT '',
                access_count INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_agent
            ON memories(agent_id)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_session
            ON memories(session_id)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_user
            ON memories(user_id)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_timestamp
            ON memories(timestamp)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_importance
            ON memories(importance)
        """)
        conn.commit()
        conn.close()
        logger.debug("MTMStore initialized at %s", self.db_path)

    def _connect(self) -> sqlite3.Connection:
        """Get a new SQLite connection."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    async def write(self, item: MemoryItem) -> str:
        """Store a memory item with embedding. Returns the item ID."""
        # Generate embedding if not already present
        if not item.embedding:
            try:
                item.embedding = await self.embedder.embed(item.content)
            except Exception as e:
                logger.warning("Embedding generation failed: %s. Using zeros.", e)
                item.embedding = [0.0] * self.embedding_dim

        emb_json = json.dumps(item.embedding) if item.embedding else None

        with self._lock:
            conn = self._connect()
            conn.execute(
                """INSERT OR REPLACE INTO memories
                   (id, content, metadata, timestamp, importance, embedding,
                    agent_id, session_id, user_id, access_count)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item.id,
                    item.content,
                    json.dumps(item.metadata),
                    item.timestamp.isoformat(),
                    item.importance,
                    emb_json,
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
        """Retrieve a specific memory item by ID."""
        with self._lock:
            conn = self._connect()
            cursor = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (item_id,)
            )
            row = cursor.fetchone()
            # Increment access count
            if row:
                conn.execute(
                    "UPDATE memories SET access_count = access_count + 1 WHERE id = ?",
                    (item_id,),
                )
                conn.commit()
            conn.close()

        if not row:
            return None
        return self._row_to_item(dict(row))

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items.

        - With text: uses embedding similarity for semantic retrieval.
        - Without text: returns recent items filtered by criteria.
        - Falls back to LIKE search if embedding fails.
        """
        # Build SQL filter conditions
        conditions, params = self._build_conditions(query)

        with self._lock:
            conn = self._connect()

            if query.text:
                # Try embedding-based semantic search first
                try:
                    query_emb = await self.embedder.embed(query.text)
                    cursor = conn.execute(
                        f"SELECT * FROM memories WHERE {conditions}",
                        params,
                    )
                    rows = cursor.fetchall()
                    conn.close()

                    scored: list[tuple[float, MemoryItem]] = []
                    for row in rows:
                        item = self._row_to_item(dict(row))
                        if item.embedding:
                            sim = cosine_similarity(query_emb, item.embedding)
                            scored.append((sim, item))
                        else:
                            # No embedding — give slight boost for text match
                            if query.text.lower() in item.content.lower():
                                scored.append((0.3, item))

                    scored.sort(key=lambda x: x[0], reverse=True)
                    return [item for _, item in scored[: query.top_k]]

                except Exception as e:
                    logger.warning(
                        "Embedding search failed, falling back to LIKE: %s", e
                    )
                    conn = self._connect()

            # Text search fallback (or empty-text recent items)
            if query.text:
                conditions += " AND content LIKE ?"
                params.append(f"%{query.text}%")

            cursor = conn.execute(
                f"""SELECT * FROM memories WHERE {conditions}
                    ORDER BY timestamp DESC LIMIT ?""",
                params + [query.top_k],
            )
            rows = cursor.fetchall()
            conn.close()

        return [self._row_to_item(dict(row)) for row in rows]

    async def update(self, item_id: str, updates: dict) -> bool:
        """Update fields of an existing memory item."""
        set_clauses: list[str] = []
        params: list = []

        for key, value in updates.items():
            if key in ("content", "importance", "agent_id", "session_id",
                       "user_id", "access_count"):
                set_clauses.append(f"{key} = ?")
                params.append(value)
            elif key == "metadata":
                set_clauses.append("metadata = ?")
                params.append(json.dumps(value))
            elif key == "timestamp":
                set_clauses.append("timestamp = ?")
                if isinstance(value, datetime):
                    params.append(value.isoformat())
                else:
                    params.append(str(value))
            elif key == "embedding":
                set_clauses.append("embedding = ?")
                params.append(json.dumps(value) if value else None)

        if not set_clauses:
            return False

        set_clause = ", ".join(set_clauses)
        with self._lock:
            conn = self._connect()
            cursor = conn.execute(
                f"UPDATE memories SET {set_clause} WHERE id = ?",
                params + [item_id],
            )
            conn.commit()
            affected = cursor.rowcount > 0
            conn.close()

        return affected

    async def delete(self, item_id: str) -> bool:
        """Remove a memory item."""
        with self._lock:
            conn = self._connect()
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (item_id,))
            conn.commit()
            affected = cursor.rowcount > 0
            conn.close()
        return affected

    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching criteria."""
        with self._lock:
            conn = self._connect()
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

    async def count(self) -> int:
        """Return the total number of stored items."""
        with self._lock:
            conn = self._connect()
            cursor = conn.execute("SELECT COUNT(*) FROM memories")
            count = cursor.fetchone()[0]
            conn.close()
        return count

    # ──────────────────────────────────────────────────────────
    # Internal helpers
    # ──────────────────────────────────────────────────────────

    def _build_conditions(self, query: MemoryQuery) -> tuple[str, list]:
        """Build SQL WHERE clause from a MemoryQuery."""
        conditions = ["1=1"]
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
            ts = query.start_time
            params.append(ts.isoformat() if isinstance(ts, datetime) else str(ts))
        if query.end_time:
            conditions.append("timestamp <= ?")
            ts = query.end_time
            params.append(ts.isoformat() if isinstance(ts, datetime) else str(ts))

        return " AND ".join(conditions), params

    def _row_to_item(self, row: dict) -> MemoryItem:
        """Convert a SQLite row dict to a MemoryItem."""
        ts_str = row.get("timestamp")
        try:
            ts = datetime.fromisoformat(ts_str) if ts_str else datetime.now()
        except (ValueError, TypeError):
            ts = datetime.now()

        emb_raw = row.get("embedding")
        embedding = None
        if emb_raw:
            try:
                embedding = json.loads(emb_raw)
            except (json.JSONDecodeError, TypeError):
                embedding = None

        meta_raw = row.get("metadata", "{}")
        try:
            metadata = json.loads(meta_raw) if meta_raw else {}
        except (json.JSONDecodeError, TypeError):
            metadata = {}

        return MemoryItem(
            id=row["id"],
            content=row["content"],
            metadata=metadata,
            timestamp=ts,
            importance=row.get("importance", 0.5),
            embedding=embedding,
            agent_id=row.get("agent_id", ""),
            session_id=row.get("session_id", ""),
            user_id=row.get("user_id", ""),
            access_count=row.get("access_count", 0),
        )
