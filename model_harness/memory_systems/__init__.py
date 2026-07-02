"""
H4: Memory Systems — Three-tier memory (STM / MTM / LTM).

Modeled on human cognition:
- STM (Short-Term): Ring buffer for current conversation (~10K tokens)
- MTM (Medium-Term): Session-scoped key-value store with embeddings (~1M tokens)
- LTM (Long-Term): Vector database with semantic retrieval (unlimited)
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from model_harness.core.interfaces import (
    IMemorySystems,
    Message,
    MessageRole,
)

logger = logging.getLogger(__name__)


# ─── Data Classes ──────────────────────────────────────────────

@dataclass
class MemoryItem:
    """A single memory entry with metadata."""
    id: str = field(default_factory=lambda: f"mem_{uuid.uuid4().hex[:12]}")
    content: str = ""
    metadata: dict = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    importance: float = 0.5           # 0.0 (trivial) → 1.0 (critical)
    embedding: list[float] | None = None
    agent_id: str = ""
    user_id: str = ""


# ─── STM: Short-Term Memory (Ring Buffer) ──────────────────────

class ShortTermMemory:
    """
    In-memory ring buffer for the current conversation.

    Stores the most recent N messages. When the buffer is full,
    oldest messages are evicted (FIFO).
    """

    def __init__(self, max_messages: int = 100):
        self._max_messages = max_messages
        self._buffers: dict[str, deque[Message]] = defaultdict(
            lambda: deque(maxlen=max_messages)
        )

    def write(self, session_id: str, message: Message) -> None:
        """Append a message to the ring buffer."""
        self._buffers[session_id].append(message)

    def read(self, session_id: str, n: int = 50) -> list[Message]:
        """Read the most recent N messages."""
        buffer = self._buffers.get(session_id, deque())
        items = list(buffer)
        return items[-n:] if n < len(items) else items

    def read_all(self, session_id: str) -> list[Message]:
        """Read all messages in the buffer."""
        return list(self._buffers.get(session_id, deque()))

    def clear(self, session_id: str) -> None:
        """Clear the buffer for a session."""
        self._buffers.pop(session_id, None)

    def count(self, session_id: str) -> int:
        """Number of messages in the buffer."""
        return len(self._buffers.get(session_id, deque()))

    @property
    def sessions(self) -> list[str]:
        """List all active session IDs."""
        return list(self._buffers.keys())


# ─── MTM: Medium-Term Memory (SQLite + Embeddings) ─────────────

class MediumTermMemory:
    """
    Session-scoped key-value store with optional embedding support.

    Backed by SQLite. Supports:
    - Arbitrary key-value storage (JSON-serialized)
    - TTL-based expiration
    - Embedding storage for future semantic retrieval
    """

    def __init__(self, db_path: str = "data/mtm.db"):
        self._db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Initialize the SQLite database schema."""
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS mtm_entries (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    embedding TEXT,
                    created_at REAL NOT NULL,
                    expires_at REAL,
                    metadata TEXT,
                    UNIQUE(session_id, key)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_mtm_session
                ON mtm_entries(session_id, key)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_mtm_expires
                ON mtm_entries(expires_at)
            """)
            conn.commit()

    async def set(
        self,
        session_id: str,
        key: str,
        value: Any,
        ttl_sec: float | None = None,
        metadata: dict | None = None,
    ) -> None:
        """Store a value in medium-term memory."""
        expires_at = (time.time() + ttl_sec) if ttl_sec else None
        value_json = json.dumps(value, default=str)
        metadata_json = json.dumps(metadata) if metadata else None

        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO mtm_entries
                (id, session_id, key, value, created_at, expires_at, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{session_id}:{key}",
                    session_id,
                    key,
                    value_json,
                    time.time(),
                    expires_at,
                    metadata_json,
                ),
            )
            conn.commit()

    async def get(self, session_id: str, key: str) -> Optional[Any]:
        """Retrieve a value from medium-term memory."""
        self._purge_expired()

        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT value FROM mtm_entries WHERE session_id = ? AND key = ?",
                (session_id, key),
            ).fetchone()

        if row:
            return json.loads(row["value"])
        return None

    async def delete(self, session_id: str, key: str) -> bool:
        """Delete a key from medium-term memory."""
        with sqlite3.connect(self._db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM mtm_entries WHERE session_id = ? AND key = ?",
                (session_id, key),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def list_keys(self, session_id: str) -> list[str]:
        """List all keys for a session."""
        self._purge_expired()

        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(
                "SELECT key FROM mtm_entries WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return [r[0] for r in rows]

    async def clear_session(self, session_id: str) -> None:
        """Remove all entries for a session."""
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "DELETE FROM mtm_entries WHERE session_id = ?",
                (session_id,),
            )
            conn.commit()

    def _purge_expired(self) -> None:
        """Remove expired entries."""
        now = time.time()
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "DELETE FROM mtm_entries WHERE expires_at IS NOT NULL AND expires_at < ?",
                (now,),
            )
            conn.commit()

    @property
    def stats(self) -> dict:
        """Get MTM statistics."""
        with sqlite3.connect(self._db_path) as conn:
            total = conn.execute("SELECT COUNT(*) FROM mtm_entries").fetchone()[0]
            sessions = conn.execute(
                "SELECT COUNT(DISTINCT session_id) FROM mtm_entries"
            ).fetchone()[0]
        return {
            "total_entries": total,
            "active_sessions": sessions,
            "db_path": self._db_path,
        }


# ─── LTM: Long-Term Memory (Vector Store) ──────────────────────

class LongTermMemory:
    """
    Persistent vector-based memory with semantic retrieval.

    Supports pluggable backends:
    - ChromaDB (default, embedded — good for MVP)
    - FAISS (local, high performance)
    - Qdrant (remote, scalable)

    Embedding providers:
    - Local: sentence-transformers (all-MiniLM-L6-v2)
    - Remote: OpenAI text-embedding-3-small
    - Model API: Use the harness's own models
    """

    def __init__(
        self,
        vector_store: str = "chromadb",
        embedding_provider: str = "local",
        embedding_model: str = "all-MiniLM-L6-v2",
        collection_name: str = "harness_ltm",
        data_dir: str = "data",
    ):
        self._vector_store_type = vector_store
        self._embedding_provider = embedding_provider
        self._embedding_model = embedding_model
        self._collection_name = collection_name
        self._data_dir = data_dir

        self._embedder = None
        self._vector_store = None
        self._initialized = False

    async def initialize(self) -> None:
        """Lazy initialization of the vector store and embedder."""
        if self._initialized:
            return

        self._embedder = self._get_embedder()
        self._vector_store = self._get_vector_store()
        self._initialized = True
        logger.info(
            "LTM initialized | store=%s | embedder=%s | model=%s",
            self._vector_store_type, self._embedding_provider, self._embedding_model,
        )

    def _get_embedder(self):
        """Get the embedding function based on configuration."""
        if self._embedding_provider == "local":
            try:
                from sentence_transformers import SentenceTransformer
                return SentenceTransformer(self._embedding_model)
            except ImportError:
                logger.warning(
                    "sentence-transformers not installed. "
                    "Install with: pip install sentence-transformers"
                )
                return None
        elif self._embedding_provider == "openai":
            # Return a lambda that calls OpenAI embeddings API
            import os
            from openai import OpenAI
            client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

            def openai_embed(texts: list[str]) -> list[list[float]]:
                response = client.embeddings.create(
                    model=self._embedding_model or "text-embedding-3-small",
                    input=texts,
                )
                return [d.embedding for d in response.data]

            return openai_embed
        else:
            logger.warning("Unknown embedding provider: %s", self._embedding_provider)
            return None

    def _get_vector_store(self):
        """Get the vector store based on configuration."""
        if self._vector_store_type == "chromadb":
            try:
                import chromadb
                persist_dir = os.path.join(self._data_dir, "chromadb")
                client = chromadb.PersistentClient(path=persist_dir)

                # Get or create collection
                try:
                    collection = client.get_collection(self._collection_name)
                except Exception:
                    collection = client.create_collection(
                        name=self._collection_name,
                        metadata={"hnsw:space": "cosine"},
                    )
                return {"type": "chromadb", "client": client, "collection": collection}
            except ImportError:
                logger.warning("chromadb not installed. Install with: pip install chromadb")
                return None
        elif self._vector_store_type == "qdrant":
            try:
                from qdrant_client import QdrantClient
                from qdrant_client.models import Distance, VectorParams

                client = QdrantClient(path=os.path.join(self._data_dir, "qdrant"))

                # Ensure collection exists
                collections = [c.name for c in client.get_collections().collections]
                if self._collection_name not in collections:
                    client.create_collection(
                        collection_name=self._collection_name,
                        vectors_config=VectorParams(
                            size=384,  # Default for all-MiniLM-L6-v2
                            distance=Distance.COSINE,
                        ),
                    )
                return {"type": "qdrant", "client": client}
            except ImportError:
                logger.warning("qdrant-client not installed. Install with: pip install qdrant-client")
                return None
        else:
            logger.warning("Unknown vector store: %s", self._vector_store_type)
            return None

    async def _ensure_init(self):
        """Ensure the LTM is initialized."""
        if not self._initialized:
            await self.initialize()

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings for a list of texts."""
        await self._ensure_init()

        if self._embedder is None:
            # Fallback: zero embedding
            return [[0.0] * 384 for _ in texts]

        if hasattr(self._embedder, "encode"):
            # sentence-transformers
            embeddings = self._embedder.encode(texts, show_progress_bar=False)
            return embeddings.tolist()
        elif callable(self._embedder):
            # OpenAI or other function
            return self._embedder(texts)
        else:
            return [[0.0] * 384 for _ in texts]

    async def store(
        self,
        content: str,
        metadata: dict | None = None,
        importance: float = 0.5,
        user_id: str = "",
        agent_id: str = "",
    ) -> str:
        """Store content in long-term memory. Returns memory ID."""
        await self._ensure_init()

        memory_id = f"mem_{uuid.uuid4().hex[:12]}"
        embedding = (await self._embed([content]))[0]

        item = MemoryItem(
            id=memory_id,
            content=content,
            metadata=metadata or {},
            importance=importance,
            embedding=embedding,
            user_id=user_id,
            agent_id=agent_id,
        )

        if self._vector_store is None:
            logger.warning("LTM: No vector store available. Memory not persisted.")
            return memory_id

        if self._vector_store["type"] == "chromadb":
            collection = self._vector_store["collection"]
            collection.add(
                ids=[item.id],
                embeddings=[item.embedding],
                documents=[item.content],
                metadatas=[{
                    "importance": item.importance,
                    "user_id": item.user_id,
                    "agent_id": item.agent_id,
                    "timestamp": item.timestamp.isoformat(),
                    **(item.metadata or {}),
                }],
            )
        elif self._vector_store["type"] == "qdrant":
            from qdrant_client.models import PointStruct
            client = self._vector_store["client"]
            client.upsert(
                collection_name=self._collection_name,
                points=[
                    PointStruct(
                        id=memory_id,
                        vector=item.embedding,
                        payload={
                            "content": item.content,
                            "importance": item.importance,
                            "user_id": item.user_id,
                            "agent_id": item.agent_id,
                            "timestamp": item.timestamp.isoformat(),
                            **(item.metadata or {}),
                        },
                    )
                ],
            )

        logger.debug("LTM stored: %s (importance=%.2f)", memory_id, importance)
        return memory_id

    async def search(
        self,
        query: str,
        k: int = 10,
        filters: dict | None = None,
    ) -> list[dict]:
        """
        Semantic search in long-term memory.

        Args:
            query: The search query
            k: Number of results to return
            filters: Optional metadata filters (e.g., {"user_id": "123"})

        Returns:
            List of dicts with keys: id, content, score, metadata
        """
        await self._ensure_init()

        if self._vector_store is None:
            return []

        query_embedding = (await self._embed([query]))[0]

        if self._vector_store["type"] == "chromadb":
            collection = self._vector_store["collection"]
            where_filter = None
            if filters:
                where_filter = filters

            results = collection.query(
                query_embeddings=[query_embedding],
                n_results=k,
                where=where_filter,
            )

            return [
                {
                    "id": results["ids"][0][i],
                    "content": results["documents"][0][i],
                    "score": 1.0 - results["distances"][0][i]
                    if results.get("distances") else 0.0,
                    "metadata": results["metadatas"][0][i] if results.get("metadatas") else {},
                }
                for i in range(len(results["ids"][0]))
            ]

        elif self._vector_store["type"] == "qdrant":
            client = self._vector_store["client"]
            results = client.search(
                collection_name=self._collection_name,
                query_vector=query_embedding,
                limit=k,
                query_filter=None,  # Could add filter support
            )
            return [
                {
                    "id": str(r.id),
                    "content": r.payload.get("content", ""),
                    "score": r.score,
                    "metadata": {k: v for k, v in r.payload.items() if k != "content"},
                }
                for r in results
            ]

        return []

    async def forget(self, memory_id: str) -> bool:
        """Remove a specific memory from LTM."""
        await self._ensure_init()

        if self._vector_store is None:
            return False

        try:
            if self._vector_store["type"] == "chromadb":
                collection = self._vector_store["collection"]
                collection.delete(ids=[memory_id])
            elif self._vector_store["type"] == "qdrant":
                from qdrant_client.models import PointIdsList
                client = self._vector_store["client"]
                client.delete(
                    collection_name=self._collection_name,
                    points_selector=PointIdsList(points=[memory_id]),
                )
            logger.debug("LTM forgotten: %s", memory_id)
            return True
        except Exception as e:
            logger.warning("Failed to forget LTM item %s: %s", memory_id, e)
            return False

    @property
    def stats(self) -> dict:
        """Get LTM statistics."""
        if self._vector_store is None:
            return {"status": "not_initialized", "count": 0}

        try:
            if self._vector_store["type"] == "chromadb":
                count = self._vector_store["collection"].count()
            elif self._vector_store["type"] == "qdrant":
                info = self._vector_store["client"].get_collection(self._collection_name)
                count = info.points_count
            else:
                count = 0
        except Exception:
            count = 0

        return {
            "status": "active",
            "store_type": self._vector_store_type,
            "embedding_provider": self._embedding_provider,
            "count": count,
        }


# ─── Memory Manager (Orchestrates all three tiers) ─────────────

class TieredMemory(IMemorySystems):
    """
    Three-tier memory manager (H4).

    Orchestrates STM, MTM, and LTM into a unified memory system.
    Implements the IMemorySystems Protocol for plug-and-play.

    Auto-promotion: Important STM items are automatically promoted
    to MTM and then to LTM based on configurable thresholds.
    """

    def __init__(
        self,
        *,
        stm_enabled: bool = True,
        mtm_enabled: bool = True,
        ltm_enabled: bool = True,
        stm_max_messages: int = 100,
        mtm_db_path: str = "data/mtm.db",
        ltm_vector_store: str = "chromadb",
        ltm_embedding_provider: str = "local",
        ltm_embedding_model: str = "all-MiniLM-L6-v2",
        ltm_collection_name: str = "harness_ltm",
        data_dir: str = "data",
        auto_promote_importance_threshold: float = 0.7,
    ):
        self._stm = ShortTermMemory(max_messages=stm_max_messages) if stm_enabled else None
        self._mtm = MediumTermMemory(db_path=mtm_db_path) if mtm_enabled else None
        self._ltm = LongTermMemory(
            vector_store=ltm_vector_store,
            embedding_provider=ltm_embedding_provider,
            embedding_model=ltm_embedding_model,
            collection_name=ltm_collection_name,
            data_dir=data_dir,
        ) if ltm_enabled else None

        self._auto_promote_threshold = auto_promote_importance_threshold
        self._stm_enabled = stm_enabled
        self._mtm_enabled = mtm_enabled
        self._ltm_enabled = ltm_enabled

        logger.info(
            "TieredMemory created | STM=%s MTM=%s LTM=%s",
            stm_enabled, mtm_enabled, ltm_enabled,
        )

    # ─── STM Interface ────────────────────────────────────────

    def stm_write(self, session_id: str, message: Message) -> None:
        """Append message to short-term memory."""
        if self._stm:
            self._stm.write(session_id, message)

    def stm_read(self, session_id: str, n: int = 50) -> list[Message]:
        """Read recent messages from short-term memory."""
        if self._stm:
            return self._stm.read(session_id, n)
        return []

    # ─── MTM Interface ────────────────────────────────────────

    async def mtm_set(
        self, session_id: str, key: str, value: Any,
        ttl_sec: float | None = None,
    ) -> None:
        """Store in medium-term memory."""
        if self._mtm:
            await self._mtm.set(session_id, key, value, ttl_sec=ttl_sec)

    async def mtm_get(self, session_id: str, key: str) -> Optional[Any]:
        """Retrieve from medium-term memory."""
        if self._mtm:
            return await self._mtm.get(session_id, key)
        return None

    async def mtm_delete(self, session_id: str, key: str) -> bool:
        """Delete from medium-term memory."""
        if self._mtm:
            return await self._mtm.delete(session_id, key)
        return False

    # ─── LTM Interface ────────────────────────────────────────

    async def ltm_store(
        self,
        content: str,
        metadata: dict | None = None,
        importance: float = 0.5,
        user_id: str = "",
        agent_id: str = "",
    ) -> str:
        """Store in long-term memory."""
        if self._ltm:
            return await self._ltm.store(
                content, metadata, importance, user_id, agent_id,
            )
        return ""

    async def ltm_search(
        self,
        query: str,
        k: int = 10,
        filters: dict | None = None,
    ) -> list[dict]:
        """Search long-term memory."""
        if self._ltm:
            return await self._ltm.search(query, k, filters)
        return []

    async def ltm_forget(self, memory_id: str) -> bool:
        """Remove from long-term memory."""
        if self._ltm:
            return await self._ltm.forget(memory_id)
        return False

    # ─── Cross-tier Operations ────────────────────────────────

    async def promote_to_ltm(
        self, session_id: str, importance: float | None = None
    ) -> int:
        """
        Promote important conversation items to long-term memory.

        Scans STM and MTM for items above the importance threshold
        and stores them in LTM.

        Returns the number of items promoted.
        """
        if not self._ltm:
            return 0

        count = 0
        threshold = importance or self._auto_promote_threshold

        # Promote from STM
        if self._stm:
            messages = self._stm.read_all(session_id)
            for msg in messages:
                imp = msg.metadata.get("importance", 0.5)
                if imp >= threshold and msg.role in (MessageRole.USER, MessageRole.ASSISTANT):
                    await self._ltm.store(
                        content=msg.content,
                        metadata={"source": "stm", "session_id": session_id, "role": msg.role.value},
                        importance=imp,
                    )
                    count += 1

        return count

    async def contextualize(
        self, session_id: str, query: str, k: int = 5
    ) -> str:
        """
        Build context for a query by searching relevant memories.

        Searches LTM for items relevant to the query and returns
        them as a formatted context string.
        """
        results = await self.ltm_search(query, k=k)
        if not results:
            return ""

        lines = ["## Relevant Past Context"]
        for r in results:
            lines.append(f"- [{r['score']:.2f}] {r['content'][:300]}")
        return "\n".join(lines)

    # ─── Session Management ────────────────────────────────────

    def clear_session(self, session_id: str) -> None:
        """Clear all memory for a session."""
        if self._stm:
            self._stm.clear(session_id)
        # Note: MTM and LTM are intentionally NOT cleared on session end.
        # They persist for future sessions. Use mtm_delete / ltm_forget for removal.

    # ─── Initialize LTM ────────────────────────────────────────

    async def initialize_ltm(self) -> None:
        """Initialize the LTM store (call before first use)."""
        if self._ltm:
            await self._ltm.initialize()

    # ─── Statistics ────────────────────────────────────────────

    @property
    def stats(self) -> dict:
        """Get memory system statistics."""
        return {
            "stm_enabled": self._stm_enabled,
            "stm_sessions": len(self._stm._buffers) if self._stm else 0,
            "mtm_enabled": self._mtm_enabled,
            "mtm_stats": self._mtm.stats if self._mtm else None,
            "ltm_enabled": self._ltm_enabled,
            "ltm_stats": self._ltm.stats if self._ltm else None,
        }
