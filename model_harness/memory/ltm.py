"""
Long-Term Memory (LTM) - Vector store + summarization (Phase 4).

Stores memories permanently with automatic summarization for long content.
Uses cosine similarity on embeddings for semantic retrieval.

Design:
  - In-memory vector store with JSON-lines disk persistence
  - Automatic summarization for long content (via model API)
  - Importance-weighted ranking for empty queries
  - Consolidation stub for future vector-DB migration
  - Graceful degradation when no model is available for summarization

Persistence:
  Each memory item is serialized to a separate ``*.json`` file under the
  storage path (one file per item, named ``<item_id>.json``). The store
  loads all files on construction and writes additively on store/summarize.
  This is adequate for prototype scale; a real vector database (ChromaDB)
  is the planned Phase 6 backend.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from model_harness.memory.store_base import MemoryStore
from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    cosine_similarity,
    estimate_tokens,
)
from model_harness.memory.embeddings import EmbeddingProvider

logger = logging.getLogger(__name__)


class LTMStore(MemoryStore):
    """Long-term memory: automatic summarization + vector storage.

    Args:
        storage_path: Directory for persistent JSON storage.
        embedding_provider: Optional pre-configured embedder.
        summarization_model_id: Model to use for content summarization.
        context_summary_threshold: Token count above which summarization triggers.
        harness: Optional ModelHarness for model-based summarization.
        embedding_dim: Dimension for fallback embeddings.
    """

    def __init__(
        self,
        storage_path: str = "data/memory/ltm",
        embedding_provider: Optional[EmbeddingProvider] = None,
        summarization_model_id: str = "glm-5.2",
        context_summary_threshold: int = 5000,
        harness: Optional[Any] = None,
        embedding_dim: int = 384,
    ):
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self.summarization_model_id = summarization_model_id
        self.context_summary_threshold = context_summary_threshold
        self.harness = harness
        self._embedder = embedding_provider
        self._fallback_dim = embedding_dim

        # In-memory store: id -> MemoryItem
        self._store: dict[str, MemoryItem] = {}
        # In-memory index: id -> embedding vector
        self._indices: dict[str, list[float]] = {}

        # Load existing items from disk
        self._load_from_disk()

    def _load_from_disk(self) -> None:
        """Load all persisted items from JSON files."""
        loaded = 0
        for filepath in self.storage_path.glob("*.json"):
            try:
                data = json.loads(filepath.read_text(encoding="utf-8"))
                item = MemoryItem.from_dict(data)
                self._store[item.id] = item
                if item.embedding:
                    self._indices[item.id] = item.embedding
                loaded += 1
            except Exception as e:
                logger.warning("Failed to load LTM item from %s: %s", filepath, e)
        if loaded:
            logger.info("LTM loaded %d items from disk", loaded)

    # ------------------------------------------------------------------ #
    # Core interface
    # ------------------------------------------------------------------ #

    async def write(self, item: MemoryItem) -> str:
        """Store a memory item with optional summarization.

        If content exceeds context_summary_threshold and a harness is
        available, the content is summarized before storage.
        """
        # Summarize long content if we have a model
        content_tokens = estimate_tokens(item.content)
        if (
            content_tokens > self.context_summary_threshold
            and self.harness is not None
        ):
            try:
                summary = await self._summarize(item.content)
                item.metadata["original_tokens"] = content_tokens
                item.metadata["summarized"] = True
                item.content = summary
                logger.info(
                    "LTM summarized item %s: %d -> %d tokens",
                    item.id,
                    content_tokens,
                    estimate_tokens(summary),
                )
            except Exception as e:
                logger.warning("LTM summarization failed, storing raw: %s", e)

        # Generate embedding if missing
        if not item.embedding:
            if self._embedder:
                try:
                    item.embedding = await self._embedder.embed(item.content)
                except Exception as e:
                    logger.warning("LTM embedding generation failed: %s", e)
                    item.embedding = [0.0] * self._fallback_dim
            else:
                item.embedding = [0.0] * self._fallback_dim

        self._store[item.id] = item
        self._indices[item.id] = item.embedding

        # Persist to disk
        self._persist(item)
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        return self._store.get(item_id)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search LTM with embedding similarity or importance ranking.

        - With text + embeddings: semantic search via cosine similarity
        - Without text: importance-weighted recent items
        - Respects agent_id, user_id, session_id, min_importance filters
        """
        # Collect candidates with filtering
        candidates: list[MemoryItem] = []
        for item in self._store.values():
            if query.min_importance > 0 and item.importance < query.min_importance:
                continue
            if query.agent_id and item.agent_id != query.agent_id:
                continue
            if query.session_id and item.session_id != query.session_id:
                continue
            if query.user_id and item.user_id != query.user_id:
                continue
            if query.start_time and item.timestamp < query.start_time:
                continue
            if query.end_time and item.timestamp > query.end_time:
                continue
            candidates.append(item)

        if not query.text:
            # Return most important + recent items
            candidates.sort(
                key=lambda x: (x.importance, x.timestamp),
                reverse=True,
            )
            return candidates[: query.top_k]

        # Semantic search with embeddings
        if self._embedder:
            try:
                query_emb = await self._embedder.embed(query.text)
                scored: list[tuple[float, MemoryItem]] = []
                for item in candidates:
                    emb = self._indices.get(item.id)
                    if emb:
                        sim = cosine_similarity(query_emb, emb)
                        scored.append((sim, item))

                scored.sort(key=lambda x: x[0], reverse=True)
                return [item for _, item in scored[: query.top_k]]
            except Exception as e:
                logger.warning("LTM semantic search failed: %s", e)

        # Fallback: keyword match
        results = [
            item
            for item in candidates
            if query.text.lower() in item.content.lower()
        ]
        return results[: query.top_k]

    async def update(self, item_id: str, updates: dict) -> bool:
        if item_id not in self._store:
            return False
        item = self._store[item_id]
        for key, value in updates.items():
            if hasattr(item, key):
                setattr(item, key, value)
        # If content changed, re-embed
        if "content" in updates and self._embedder:
            try:
                item.embedding = await self._embedder.embed(item.content)
                self._indices[item_id] = item.embedding
            except Exception:
                pass
        self._persist(item)
        return True

    async def delete(self, item_id: str) -> bool:
        if item_id not in self._store:
            return False
        del self._store[item_id]
        self._indices.pop(item_id, None)
        filepath = self.storage_path / f"{item_id}.json"
        if filepath.exists():
            filepath.unlink()
        return True

    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        if agent_id:
            to_remove = [
                k for k, v in self._store.items() if v.agent_id == agent_id
            ]
        elif session_id:
            to_remove = [
                k for k, v in self._store.items() if v.session_id == session_id
            ]
        else:
            to_remove = list(self._store.keys())

        for k in to_remove:
            await self.delete(k)

    @property
    def count(self) -> int:
        """Return total number of stored memories."""
        return len(self._store)

    # ------------------------------------------------------------------ #
    # Summarization
    # ------------------------------------------------------------------ #

    async def _summarize(self, content: str) -> str:
        """Use a model to summarize long content for LTM storage.

        Falls back to truncation if the model is unavailable.
        """
        prompt = (
            "Summarize the following content into a concise representation "
            "that preserves all key facts, decisions, and outcomes:\n\n"
            f"{content[:8000]}\n\n"
            "Summary:"
        )

        try:
            response = await self.harness.query(
                prompt=prompt,
                model_id=self.summarization_model_id,
                temperature=0.3,
            )
            if response and response.message and response.message.content:
                return response.message.content.strip()
        except Exception as e:
            logger.warning("Model summarization failed: %s", e)

        # Fallback: truncate
        return content[: self.context_summary_threshold * 4]

    # ------------------------------------------------------------------ #
    # Consolidation (best-effort in-memory; full vector-DB is Phase 6)
    # ------------------------------------------------------------------ #

    async def consolidate(
        self,
        similarity_threshold: float = 0.85,
        min_importance: float = 0.1,
        max_age_days: int = 30,
    ) -> dict:
        """Periodic consolidation: merge similar memories, prune low-importance.

        This is a best-effort implementation using in-memory vectors.
        Full vector-DB-based consolidation is Phase 6 scope.

        Returns a summary dict with counts.
        """
        pruned = 0
        merged = 0

        # 1. Prune low-importance, old items
        cutoff_date = datetime.now() - timedelta(days=max_age_days)
        to_prune = [
            item_id
            for item_id, item in self._store.items()
            if item.importance < min_importance and item.timestamp < cutoff_date
        ]
        for item_id in to_prune:
            await self.delete(item_id)
            pruned += 1

        # 2. Find and merge near-duplicates
        if self._embedder:
            item_ids = list(self._store.keys())
            for i in range(len(item_ids)):
                if item_ids[i] not in self._store:
                    continue
                item_a = self._store[item_ids[i]]
                emb_a = self._indices.get(item_ids[i])
                if not emb_a:
                    continue

                for j in range(i + 1, len(item_ids)):
                    if item_ids[j] not in self._store:
                        continue
                    emb_b = self._indices.get(item_ids[j])
                    if not emb_b:
                        continue

                    sim = cosine_similarity(emb_a, emb_b)
                    if sim >= similarity_threshold:
                        # Merge j into i: keep higher importance
                        item_b = self._store[item_ids[j]]
                        if item_b.importance > item_a.importance:
                            item_a.importance = item_b.importance
                        item_a.access_count += item_b.access_count
                        self._persist(item_a)
                        await self.delete(item_ids[j])
                        merged += 1

        logger.info(
            "LTM consolidation complete: pruned=%d, merged=%d", pruned, merged
        )
        return {"pruned": pruned, "merged": merged}

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def _persist(self, item: MemoryItem) -> None:
        """Write a single item to disk as JSON."""
        filepath = self.storage_path / f"{item.id}.json"
        data = item.to_dict()
        # Store embedding alongside other data
        if item.embedding:
            data["embedding"] = item.embedding
        filepath.write_text(json.dumps(data, ensure_ascii=False, default=str))
