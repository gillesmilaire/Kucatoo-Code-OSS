# Model Harness — Phase 4: Memory Systems (STM / MTM / LTM)

> **PRD Series**: Model-Harness  
> **Phase**: 4 — Memory Systems  
> **Target Models**: `glm-5.2-code`, `kimi-for-coding`, `kimi-for-coding-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`  
> **Status**: Draft v1.0  
> **Estimated Effort**: 3–4 sprints (6–8 weeks)  
> **Depends on**: Phase 3 (Agent Framework)

---

## 1. Executive Summary

### 1.1 Problem Statement

Current agents have **no persistent memory** across runs:

- **Short-term**: Conversation context is rebuilt each turn (wasteful token usage)
- **Medium-term**: Across agent steps, only raw message history is kept (no structured recall)
- **Long-term**: No memory persists between agent sessions at all
- **Context window limits**: Long conversations are truncated; valuable information is lost

### 1.2 Vision

A **three-tier memory system** modeled on human cognition:

| Tier | Analogy | Duration | Capacity | Implementation |
|------|---------|----------|----------|----------------|
| **STM** (Short-Term) | Working memory | Current conversation | ~10K tokens | In-memory ring buffer |
| **MTM** (Medium-Term) | Notes/scratchpad | Current session | ~1M tokens | SQLite + embeddings |
| **LTM** (Long-Term) | Episodic memory | Permanent | Unlimited | Vector DB + summarization |

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| STM recall accuracy | 100% within window | Direct message replay |
| MTM retrieval precision@5 | > 85% | RAG evaluation |
| LTM relevance@10 | > 75% | Human-rated relevance |
| Token savings vs. full history | 40–60% | Compare with/without memory |
| Memory write latency | < 50ms | p99 storage time |

---

## 2. Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Agent Framework (Phase 3)                  │
│  Agent.run() → requests memory →                            │
├─────────────────────────────────────────────────────────────┤
│                  Phase 4: Memory System                       │
│                                                               │
│  ┌───────────────────────────────────────────────────────┐   │
│  │              Memory Manager (Orchestrator)             │   │
│  │  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐  │   │
│  │  │  write()     │ │  read()      │ │  forget()    │  │   │
│  │  └──────────────┘ └──────────────┘ └──────────────┘  │   │
│  └───────────────────────────────────────────────────────┘   │
│                                                               │
│  ┌──────────────┐ ┌──────────────┐ ┌────────────────────┐    │
│  │   STM:       │ │  MTM:        │ │  LTM:              │    │
│  │  Ring Buffer │ │ SQLite +     │ │ Vector DB +        │    │
│  │  (in-memory) │ │ Embeddings   │ │ Summarization      │    │
│  └──────────────┘ └──────────────┘ └────────────────────┘    │
│                                                               │
│  ┌───────────────────────────────────────────────────────┐   │
│  │           Embedding Provider (Pluggable)               │   │
│  │  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐  │   │
│  │  │  Local       │ │  Remote API  │ │  Hybrid      │  │   │
│  │  │  (sentence-  ││  (text-embed- │ │  (Fallback   │  │   │
│  │  │   transformers)  ding-3)      │ │   chain)     │  │   │
│  │  └──────────────┘ └──────────────┘ └──────────────┘  │   │
│  └───────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 Core Memory Types & Interfaces

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Any
import uuid

@dataclass
class MemoryItem:
    """A single memory entry with metadata."""
    id: str = field(default_factory=lambda: f"mem_{uuid.uuid4().hex[:12]}")
    content: str = ""
    metadata: dict = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    importance: float = 0.5  # 0.0 (trivial) to 1.0 (critical)
    embedding: Optional[list[float]] = None
    agent_id: str = ""
    session_id: str = ""
    user_id: str = ""

@dataclass
class MemoryQuery:
    """Query parameters for memory retrieval."""
    text: str = ""
    top_k: int = 5
    min_importance: float = 0.0
    agent_id: Optional[str] = None
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    tags: Optional[list[str]] = None

class MemoryStore(ABC):
    """Abstract interface for a memory storage backend."""

    @abstractmethod
    async def write(self, item: MemoryItem) -> str:
        """Store a memory item. Returns the item ID."""
        ...

    @abstractmethod
    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID."""
        ...

    @abstractmethod
    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items matching the query."""
        ...

    @abstractmethod
    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or content of an existing memory item."""
        ...

    @abstractmethod
    async def delete(self, item_id: str) -> bool:
        """Remove a memory item."""
        ...

    @abstractmethod
    async def clear(self, agent_id: Optional[str] = None, session_id: Optional[str] = None):
        """Clear memories matching criteria."""
        ...
```

### 3.2 STM — Short-Term Memory (Ring Buffer)

```python
from collections import OrderedDict

class STMStore(MemoryStore):
    """Short-term memory: in-memory ring buffer.
    
    Keeps the most recent N memories. Oldest are evicted when buffer is full.
    Used for active conversation context within a single agent run.
    """

    def __init__(self, max_items: int = 100, max_tokens: int = 10000):
        self.max_items = max_items
        self.max_tokens = max_tokens
        self._buffer: OrderedDict[str, MemoryItem] = OrderedDict()
        self._token_count = 0

    async def write(self, item: MemoryItem) -> str:
        # Rough token count
        item_tokens = len(item.content) // 4

        # Evict oldest if over token budget
        while self._token_count + item_tokens > self.max_tokens and self._buffer:
            oldest_key, oldest_item = self._buffer.popitem(last=False)
            self._token_count -= len(oldest_item.content) // 4

        # Evict oldest if over item count
        while len(self._buffer) >= self.max_items:
            oldest_key, oldest_item = self._buffer.popitem(last=False)
            self._token_count -= len(oldest_item.content) // 4

        self._buffer[item.id] = item
        self._token_count += item_tokens
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        return self._buffer.get(item_id)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        # STM: simple recency-based + text match
        results = []
        for item in reversed(self._buffer.values()):
            if len(results) >= query.top_k:
                break
            if query.min_importance > 0 and item.importance < query.min_importance:
                continue
            if query.text and query.text.lower() not in item.content.lower():
                continue
            results.append(item)
        return results

    async def update(self, item_id: str, updates: dict) -> bool:
        if item_id not in self._buffer:
            return False
        item = self._buffer[item_id]
        for key, value in updates.items():
            if hasattr(item, key):
                setattr(item, key, value)
        return True

    async def delete(self, item_id: str) -> bool:
        if item_id in self._buffer:
            old_item = self._buffer.pop(item_id)
            self._token_count -= len(old_item.content) // 4
            return True
        return False

    async def clear(self, agent_id=None, session_id=None):
        if agent_id:
            to_remove = [k for k, v in self._buffer.items() if v.agent_id == agent_id]
        elif session_id:
            to_remove = [k for k, v in self._buffer.items() if v.session_id == session_id]
        else:
            to_remove = list(self._buffer.keys())

        for k in to_remove:
            old_item = self._buffer.pop(k)
            self._token_count -= len(old_item.content) // 4

    async def get_context_window(self, max_tokens: int = 4000) -> str:
        """Build a context string from recent memories, token-aware."""
        items = list(self._buffer.values())
        context_parts = []
        used_tokens = 0

        for item in reversed(items):
            item_tokens = len(item.content) // 4
            if used_tokens + item_tokens > max_tokens:
                break
            context_parts.insert(0, item.content)
            used_tokens += item_tokens

        return "\n".join(context_parts)
```

### 3.3 MTM — Medium-Term Memory (Embedded SQLite)

```python
import sqlite3
import json
import numpy as np
from pathlib import Path

class MTMStore(MemoryStore):
    """Medium-term memory: SQLite with embedding-based retrieval.
    
    Persists across agent runs within a session (e.g., day-long coding session).
    Uses cosine similarity on embeddings for semantic retrieval.
    """

    def __init__(
        self,
        db_path: str = "memory/mtm.db",
        embedding_dim: int = 384,
        embedding_provider: Optional["EmbeddingProvider"] = None,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding_dim = embedding_dim
        self.embedder = embedding_provider or EmbeddingProvider()
        self._init_db()

    def _init_db(self):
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
                user_id TEXT DEFAULT ''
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
            CREATE INDEX IF NOT EXISTS idx_memories_timestamp
            ON memories(timestamp)
        """)
        conn.commit()
        conn.close()

    async def write(self, item: MemoryItem) -> str:
        # Generate embedding
        if not item.embedding:
            try:
                item.embedding = await self.embedder.embed(item.content)
            except Exception:
                item.embedding = [0.0] * self.embedding_dim

        conn = sqlite3.connect(str(self.db_path))
        conn.execute(
            """INSERT OR REPLACE INTO memories
               (id, content, metadata, timestamp, importance, embedding, agent_id, session_id, user_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                item.id,
                item.content,
                json.dumps(item.metadata),
                item.timestamp.isoformat(),
                item.importance,
                json.dumps(item.embedding),
                item.agent_id,
                item.session_id,
                item.user_id,
            ),
        )
        conn.commit()
        conn.close()
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        conn = sqlite3.connect(str(self.db_path))
        cursor = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (item_id,)
        )
        row = cursor.fetchone()
        conn.close()

        if not row:
            return None
        return self._row_to_item(row)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        conn = sqlite3.connect(str(self.db_path))

        # Build SQL conditions
        conditions = ["1=1"]
        params = []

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

        # If we have text query, use embedding similarity
        if query.text:
            try:
                query_emb = await self.embedder.embed(query.text)
                # Fetch all candidates (optimize with approximate NN in Phase 6)
                cursor = conn.execute(
                    f"SELECT *, embedding FROM memories WHERE {where_clause}",
                    params,
                )
                results = []
                for row in cursor.fetchall():
                    item = self._row_to_item(row)
                    if item.embedding:
                        sim = self._cosine_similarity(query_emb, item.embedding)
                        results.append((sim, item))

                results.sort(key=lambda x: x[0], reverse=True)
                conn.close()
                return [item for _, item in results[:query.top_k]]

            except Exception:
                # Fallback to text search
                pass

        # Text search fallback
        cursor = conn.execute(
            f"SELECT * FROM memories WHERE {where_clause} AND content LIKE ? ORDER BY timestamp DESC LIMIT ?",
            params + [f"%{query.text}%", query.top_k],
        )
        rows = cursor.fetchall()
        conn.close()
        return [self._row_to_item(row) for row in rows]

    async def update(self, item_id: str, updates: dict) -> bool:
        set_clauses = []
        params = []
        for key, value in updates.items():
            if key in ("content", "importance", "agent_id", "session_id", "user_id"):
                set_clauses.append(f"{key} = ?")
                params.append(value)
            elif key == "metadata":
                set_clauses.append("metadata = ?")
                params.append(json.dumps(value))

        if not set_clauses:
            return False

        set_clause = ", ".join(set_clauses)
        conn = sqlite3.connect(str(self.db_path))
        cursor = conn.execute(
            f"UPDATE memories SET {set_clause} WHERE id = ?",
            params + [item_id],
        )
        conn.commit()
        affected = cursor.rowcount > 0
        conn.close()
        return affected

    async def delete(self, item_id: str) -> bool:
        conn = sqlite3.connect(str(self.db_path))
        cursor = conn.execute("DELETE FROM memories WHERE id = ?", (item_id,))
        conn.commit()
        affected = cursor.rowcount > 0
        conn.close()
        return affected

    async def clear(self, agent_id=None, session_id=None):
        conn = sqlite3.connect(str(self.db_path))
        if agent_id:
            conn.execute("DELETE FROM memories WHERE agent_id = ?", (agent_id,))
        elif session_id:
            conn.execute("DELETE FROM memories WHERE session_id = ?", (session_id,))
        else:
            conn.execute("DELETE FROM memories")
        conn.commit()
        conn.close()

    def _row_to_item(self, row) -> MemoryItem:
        return MemoryItem(
            id=row[0],
            content=row[1],
            metadata=json.loads(row[2]) if row[2] else {},
            timestamp=datetime.fromisoformat(row[3]),
            importance=row[4],
            embedding=json.loads(row[5]) if row[5] else None,
            agent_id=row[6],
            session_id=row[7],
            user_id=row[8],
        )

    def _cosine_similarity(self, a: list[float], b: list[float]) -> float:
        a = np.array(a, dtype=np.float32)
        b = np.array(b, dtype=np.float32)
        if np.linalg.norm(a) == 0 or np.linalg.norm(b) == 0:
            return 0.0
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
```

### 3.4 LTM — Long-Term Memory (Summarization + Vector DB)

```python
class LTMStore(MemoryStore):
    """Long-term memory: automatic summarization + vector storage.
    
    Summarizes long conversations into compressed representations.
    Stores in a lightweight vector DB (ChromaDB or FAISS).
    Can be pruned/consolidated periodically.
    """

    def __init__(
        self,
        storage_path: str = "memory/ltm",
        summarization_model_id: str = "GLM-5.2",
        context_summary_threshold: int = 5000,  # Tokens before summarization triggers
        harness: Optional["ModelHarness"] = None,
    ):
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self.summarization_model_id = summarization_model_id
        self.context_summary_threshold = context_summary_threshold
        self.harness = harness
        self._store: dict[str, MemoryItem] = {}
        self._indices: dict[str, list[float]] = {}  # id → embedding

    async def write(self, item: MemoryItem) -> str:
        # For LTM, we may summarize if content is too long
        if len(item.content) // 4 > self.context_summary_threshold and self.harness:
            summary = await self._summarize(item.content)
            item.content = summary
            item.metadata["original_length"] = len(item.content)
            item.metadata["summarized"] = True

        # Generate embedding
        try:
            embedder = EmbeddingProvider()
            item.embedding = await embedder.embed(item.content)
        except Exception:
            item.embedding = [0.0] * 384

        self._store[item.id] = item
        self._indices[item.id] = item.embedding

        # Persist to disk (simple JSON lines for now)
        self._persist(item)
        return item.id

    async def _summarize(self, content: str) -> str:
        """Use a model to summarize long content for LTM storage."""
        prompt = (
            "Summarize the following conversation/context into a concise "
            "representation that preserves all key facts, decisions, and outcomes:\n\n"
            f"{content[:8000]}\n\n"  # Truncate for summarization context
            "Summary:"
        )
        response_parts = []
        async for chunk in self.harness.query(
            prompt=prompt,
            model_id=self.summarization_model_id,
            temperature=0.3,
        ):
            if chunk.content:
                response_parts.append(chunk.content)

        return "".join(response_parts)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        if not query.text:
            # Return recent items sorted by importance
            items = sorted(
                self._store.values(),
                key=lambda x: (x.importance, x.timestamp),
                reverse=True,
            )
            return items[:query.top_k]

        # Embedding-based search
        try:
            embedder = EmbeddingProvider()
            query_emb = await embedder.embed(query.text)

            scored = []
            for item_id, emb in self._indices.items():
                item = self._store.get(item_id)
                if not item:
                    continue

                # Apply filters
                if query.min_importance > 0 and item.importance < query.min_importance:
                    continue
                if query.agent_id and item.agent_id != query.agent_id:
                    continue
                if query.user_id and item.user_id != query.user_id:
                    continue

                sim = self._cosine_similarity(query_emb, emb)
                scored.append((sim, item))

            scored.sort(key=lambda x: x[0], reverse=True)
            return [item for _, item in scored[:query.top_k]]

        except Exception:
            return []

    async def consolidate(self):
        """Periodic consolidation: merge similar memories, prune low-importance ones."""
        # 1. Find clusters of similar memories
        # 2. Merge clusters into single summarized memory
        # 3. Remove memories with importance < 0.1 and age > 30 days
        # (Implementation depends on vector DB choice — Phase 6 scope)
        pass

    def _persist(self, item: MemoryItem):
        filepath = self.storage_path / f"{item.id}.json"
        data = {
            "id": item.id,
            "content": item.content,
            "metadata": item.metadata,
            "timestamp": item.timestamp.isoformat(),
            "importance": item.importance,
            "agent_id": item.agent_id,
            "session_id": item.session_id,
            "user_id": item.user_id,
        }
        filepath.write_text(json.dumps(data, ensure_ascii=False))

    def _cosine_similarity(self, a: list[float], b: list[float]) -> float:
        a = np.array(a, dtype=np.float32)
        b = np.array(b, dtype=np.float32)
        if np.linalg.norm(a) == 0 or np.linalg.norm(b) == 0:
            return 0.0
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))

    # Stub methods for completeness
    async def read(self, item_id: str) -> Optional[MemoryItem]:
        return self._store.get(item_id)

    async def update(self, item_id: str, updates: dict) -> bool:
        if item_id not in self._store:
            return False
        item = self._store[item_id]
        for key, value in updates.items():
            if hasattr(item, key):
                setattr(item, key, value)
        return True

    async def delete(self, item_id: str) -> bool:
        if item_id in self._store:
            del self._store[item_id]
            self._indices.pop(item_id, None)
            filepath = self.storage_path / f"{item_id}.json"
            if filepath.exists():
                filepath.unlink()
            return True
        return False

    async def clear(self, agent_id=None, session_id=None):
        if agent_id:
            to_remove = [k for k, v in self._store.items() if v.agent_id == agent_id]
        elif session_id:
            to_remove = [k for k, v in self._store.items() if v.session_id == session_id]
        else:
            to_remove = list(self._store.keys())

        for k in to_remove:
            await self.delete(k)
```

### 3.5 Embedding Provider

```python
class EmbeddingProvider:
    """Pluggable embedding provider with automatic fallback."""

    def __init__(self):
        self._providers: list[EmbeddingEngine] = []
        self._load_providers()

    def _load_providers(self):
        # Try local first (fast, no API cost)
        try:
            self._providers.append(LocalEmbeddingEngine())
        except ImportError:
            pass

        # Try remote API
        try:
            self._providers.append(RemoteEmbeddingEngine())
        except Exception:
            pass

        # Always fallback to simple hash-based (poor quality but always works)
        self._providers.append(FallbackEmbeddingEngine())

    async def embed(self, text: str) -> list[float]:
        last_error = None
        for provider in self._providers:
            try:
                return await provider.embed(text)
            except Exception as e:
                last_error = e
                continue
        raise RuntimeError(f"All embedding providers failed: {last_error}")

class EmbeddingEngine(ABC):
    @abstractmethod
    async def embed(self, text: str) -> list[float]: ...

class LocalEmbeddingEngine(EmbeddingEngine):
    """Uses sentence-transformers for local embedding."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(model_name)

    async def embed(self, text: str) -> list[float]:
        # Run in thread pool to avoid blocking
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None, self.model.encode, text
        )
        return result.tolist()

class RemoteEmbeddingEngine(EmbeddingEngine):
    """Uses OpenAI-compatible API for embedding."""

    def __init__(self, model: str = "text-embedding-3-small"):
        self.client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )
        self.model = model

    async def embed(self, text: str) -> list[float]:
        response = self.client.embeddings.create(
            model=self.model,
            input=text,
        )
        return response.data[0].embedding

class FallbackEmbeddingEngine(EmbeddingEngine):
    """Last resort: simple hash-based embedding (384-dim)."""

    async def embed(self, text: str) -> list[float]:
        import hashlib
        dim = 384
        vec = [0.0] * dim
        words = text.split()
        for word in words:
            h = hashlib.md5(word.encode()).digest()
            for i in range(min(len(h), dim)):
                vec[i] += h[i] / 255.0
        # Normalize
        norm = sum(v*v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec
```

### 3.6 Memory Manager (Orchestrator)

```python
class MemoryManager:
    """Central orchestrator for all three memory tiers."""

    def __init__(
        self,
        stm: Optional[MemoryStore] = None,
        mtm: Optional[MemoryStore] = None,
        ltm: Optional[MemoryStore] = None,
    ):
        self.stm = stm or STMStore()
        self.mtm = mtm or MTMStore()
        self.ltm = ltm or LTMStore()

    async def remember(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
    ) -> str:
        """Store a memory across all tiers (durability by tier)."""
        item = MemoryItem(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata or {},
        )

        # Write to STM (fast, in-memory)
        stm_id = await self.stm.write(item)
        item.id = stm_id

        # Write to MTM (persistent, embedded)
        mtm_id = await self.mtm.write(item)

        # Write to LTM if important enough
        if importance >= 0.7:
            await self.ltm.write(item)

        return stm_id

    async def recall(
        self,
        query: str,
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> list[MemoryItem]:
        """Search across all memory tiers, merging results."""

        query_obj = MemoryQuery(
            text=query,
            top_k=top_k,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
        )

        # Search all tiers in parallel
        stm_results, mtm_results, ltm_results = await asyncio.gather(
            self.stm.search(query_obj),
            self.mtm.search(query_obj),
            self.ltm.search(query_obj),
        )

        # Merge with dedup (prefer STM > MTM > LTM)
        seen_ids = set()
        merged = []

        for tier_results in [stm_results, mtm_results, ltm_results]:
            for item in tier_results:
                if item.id not in seen_ids:
                    seen_ids.add(item.id)
                    merged.append(item)

        return merged[:top_k]

    async def summarize_context(self, max_tokens: int = 4000) -> str:
        """Build a summarized context for agent prompt injection."""
        # Get recent STM context
        stm_context = await self.stm.get_context_window(max_tokens // 2)

        # Get important MTM memories
        mtm_items = await self.mtm.search(
            MemoryQuery(text="", top_k=5, min_importance=0.5)
        )
        mtm_context = "\n".join(
            f"[{item.timestamp.strftime('%H:%M')}] {item.content[:200]}"
            for item in mtm_items
        )

        return (
            f"=== Recent Context ===\n{stm_context}\n\n"
            f"=== Key Memories ===\n{mtm_context}"
        )

    async def forget(self, item_id: str) -> bool:
        """Delete a memory from all tiers."""
        stm = await self.stm.delete(item_id)
        mtm = await self.mtm.delete(item_id)
        ltm = await self.ltm.delete(item_id)
        return stm or mtm or ltm

    async def clear_session(self, session_id: str):
        """Clear all memories for a session."""
        await asyncio.gather(
            self.stm.clear(session_id=session_id),
            self.mtm.clear(session_id=session_id),
            self.ltm.clear(session_id=session_id),
        )
```

### 3.7 Agent Integration

The `MemoryManager` integrates into the agent loop from Phase 3:

```python
class MemoryAwareAgent(ReflectiveAgent):
    """Agent extended with memory capabilities."""

    def __init__(self, *args, memory_manager: Optional[MemoryManager] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.memory = memory_manager or MemoryManager()

    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        # Load relevant memories before starting
        memories = await self.memory.recall(
            query=goal,
            agent_id=self.state.agent_id,
            user_id=kwargs.get("user_id"),
        )

        # Inject memories into system prompt
        if memories:
            memory_context = "\n".join(
                f"- {m.content[:150]}..." for m in memories[:3]
            )
            self.system_prompt += f"\n\nRelevant past context:\n{memory_context}"

        # Run the agent loop
        async for step in super().run(goal, **kwargs):
            # After each step, store important observations
            if step.observation and step.status in (AgentStatus.COMPLETED, AgentStatus.FAILED):
                await self.memory.remember(
                    content=f"Step {step.step_number}: {step.thought[:100]} → {step.observation[:200]}",
                    importance=0.6 if step.status == AgentStatus.COMPLETED else 0.3,
                    agent_id=self.state.agent_id,
                    session_id=self.state.agent_id,
                    metadata={"step": step.step_number, "status": step.status.value},
                )

            yield step

        # Final summary storage
        if self.state.status == AgentStatus.COMPLETED:
            await self.memory.remember(
                content=f"Completed: {goal}",
                importance=0.8,
                agent_id=self.state.agent_id,
                metadata={"steps": len(self.state.steps), "plan": self.state.plan},
            )
```

---

## 4. Storage Configuration

### 4.1 YAML Schema

```yaml
# memory-config.yaml
memory:
  default_tier: "mtm"  # stm | mtm | ltm | auto

  stm:
    max_items: 100
    max_tokens: 10000
    type: "ring_buffer"

  mtm:
    db_path: "memory/mtm.db"
    embedding_dim: 384
    embedding_model: "all-MiniLM-L6-v2"  # Local embedding model
    type: "sqlite_embeddings"
    auto_prune_days: 7  # Remove memories older than N days

  ltm:
    storage_path: "memory/ltm"
    summarization_model: "GLM-5.2"
    context_summary_threshold: 5000
    consolidation_interval_hours: 24
    type: "vector_summary"

  embedding:
    providers:
      - type: "local"
        model: "all-MiniLM-L6-v2"
        priority: 1
      - type: "remote"
        model: "text-embedding-3-small"
        api_key_env: "OPENAI_API_KEY"
        priority: 2
      - type: "fallback"
        priority: 3
```

---

## 5. Implementation Plan

### Sprint 1: STM + Core Interfaces (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `MemoryItem` + `MemoryQuery` dataclasses | Dev | 3 | Data models |
| `MemoryStore` ABC | TL | 2 | Interface |
| `STMStore` (ring buffer) | Dev | 6 | STM implementation |
| Memory token accounting | Dev | 4 | Token budget management |
| Unit tests for STM | Dev | 4 | Test suite |

### Sprint 2: MTM + Embeddings (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `MTMStore` with SQLite + embeddings | Dev | 10 | MTM implementation |
| `EmbeddingProvider` with fallback chain | TL | 6 | Pluggable embedder |
| Local embedding via sentence-transformers | Dev | 4 | Local engine |
| Remote embedding via OpenAI API | Dev | 3 | Remote engine |
| Cosine similarity search | Dev | 4 | Search implementation |
| MTM unit tests | Dev | 5 | Test suite |

### Sprint 3: LTM + Memory Manager (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `LTMStore` with summarization | Dev | 8 | LTM implementation |
| Automatic summarization using GLM | Dev | 6 | Model-based compression |
| `MemoryManager` orchestrator | TL | 6 | Multi-tier orchestration |
| Memory-aware agent integration | Dev | 6 | Phase 3 integration |
| `recall()` with cross-tier merge | Dev | 4 | Unified retrieval |
| LTM consolidation stubs | Dev | 3 | Periodic cleanup |

### Sprint 4: Testing & Optimization (Weeks 7–8)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| E2E memory persistence tests | Dev | 6 | Integration tests |
| Memory injection into agent prompts | TL | 4 | Context building |
| Performance benchmarks (latency/recall) | Dev | 5 | Benchmark report |
| Memory pruning / TTL policies | Dev | 4 | Auto-cleanup |
| Token savings analysis | Dev | 3 | Compare with/without memory |
| Documentation + memory guide | TL | 4 | Developer docs |

---

## 6. Token Savings Analysis

| Scenario | Without Memory | With Memory | Savings |
|----------|---------------|-------------|---------|
| Single-turn query | 100% context | 100% context | 0% |
| 5-turn conversation | 5× initial tokens | 2× (summarized) | 60% |
| 20-turn conversation | 20× initial tokens | 3× (compressed) | 85% |
| Cross-session (same user) | Full rebuild | Relevant LTM recall | 70% avg |

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| Embedding model unavailable | Medium | High | Fallback chain (local → remote → hash) |
| SQLite performance degrades with size | Medium | Medium | Periodic VACUUM; partition by date |
| LTM summarization loses details | High | Medium | Store original alongside summary; importance-weighted retention |
| Memory poisoning (bad memories degrade performance) | Low | Medium | Importance decay over time; manual memory editing API |
| Cross-user memory leakage | Low | Critical | Strict user_id isolation in all queries |

---

## 8. Acceptance Criteria

### STM — Short-Term Memory (Ring Buffer)
- [ ] **AC-4.1**: Write 150 items to STM(max_items=100): oldest 50 are evicted, `len(buffer) == 100` with correct chronological ordering
- [ ] **AC-4.2**: Write items totaling 15K estimated tokens to STM(max_tokens=10000): oldest entries evicted until `_token_count <= 10000`
- [ ] **AC-4.3**: `get_context_window(max_tokens=2000)` returns the most recent items whose combined tokens ≤ 2000, in chronological order
- [ ] **AC-4.4**: STM search with empty query returns most recent items (reverse chronological), limited by `top_k`
- [ ] **AC-4.5**: STM search with text="error" returns only items containing "error" (case-insensitive), respecting `min_importance` filter

### MTM — Medium-Term Memory (SQLite + Embeddings)
- [ ] **AC-4.6**: Write 1000 MemoryItems to MTM → all retrievable via `read(id)` in under 5ms each
- [ ] **AC-4.7**: Semantic search "database connection error" → top-5 results contain items about DB errors, with `precision@5 > 85%` on curated test set
- [ ] **AC-4.8**: Time-range filter: `start_time=2025-01-01, end_time=2025-01-31` → only items within that range returned
- [ ] **AC-4.9**: Agent isolation: `agent_id="A"` search does not return items for `agent_id="B"`
- [ ] **AC-4.10**: MTM `update(item_id, {"importance": 0.9})` persists across process restarts (SQLite durability)

### LTM — Long-Term Memory (Vector DB + Summarization)
- [ ] **AC-4.11**: Write 100 items, each with 1536-dim embedding, to ChromaDB → `relevance@10 > 75%` on human-rated benchmark of 50 queries
- [ ] **AC-4.12**: Summarization pipeline: ingest 10 related memory items → `summarize()` produces a single condensed item preserving all key facts (manual review)
- [ ] **AC-4.13**: Importance decay: item with `importance=1.0` after 30 days of no access → importance decays to ≤ 0.7 (configurable decay rate)
- [ ] **AC-4.14**: LTM `clear(agent_id="X")` removes all items for agent X but leaves agent Y's items intact
- [ ] **AC-4.15**: Embedding fallback: remote embedding API fails → falls back to local `sentence-transformers` → if that fails → hash-based retrieval (graceful degradation logged)

### MemoryManager Orchestrator
- [ ] **AC-4.16**: `MemoryManager.write(item, tier="stm")` routes to STM; `tier="ltm"` routes to LTM with embedding generation
- [ ] **AC-4.17**: `MemoryManager.read(query, tiers=["stm","mtm"])` searches STM first, then MTM, merges results deduplicated by content hash
- [ ] **AC-4.18**: Cascade promotion: STM item with `importance > 0.7` auto-promoted to MTM; MTM item accessed 5+ times auto-promoted to LTM
- [ ] **AC-4.19**: Write latency p99 < 50ms for STM, < 200ms for MTM, < 500ms for LTM (excluding embedding API time)

### Token Savings Verification
- [ ] **AC-4.20**: 20-turn conversation without memory → full 20-turn history sent to model (> 15K tokens). With memory → ≤ 5K tokens sent (context window from STM + MTM retrieval). Savings ≥ 60%
- [ ] **AC-4.21**: Cross-session recall: user asks "Remember what we discussed about the database schema last week?" → LTM retrieves relevant items from prior session with relevance@3 > 75%

### Integration Handoff
- [ ] **AC-4.22**: Agent (Phase 3) calls `memory_manager.write()` after each step and `memory_manager.read()` during `_build_messages()` — interface is stable
- [ ] **AC-4.23**: Workflow Engine (Phase 5) uses `MemoryManager` for cross-step context sharing — `session_id` scoping works correctly

---

*End of Phase 4 PRD. Next: Phase 5 — Workflow Engine & Scheduler.*
