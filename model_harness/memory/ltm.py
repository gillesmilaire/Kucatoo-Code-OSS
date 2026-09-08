"""
Long-Term Memory (LTM) - Vector store + summarization (Phase 4).

Stores memories permanently with automatic summarization for long content.
Uses cosine similarity on embeddings for semantic retrieval.

Design:
  - ChromaDB-backed vector index (when chromadb is importable) with an
    in-memory vector index as the zero-dependency fallback
  - JSON-lines-per-item disk persistence (canonical durability format)
  - Automatic summarization for long content (via model API)
  - Importance-weighted ranking for empty queries
  - Chroma-accelerated consolidation (no O(n²) Python pairwise scan when
    the vector DB is active)
  - Graceful degradation when no model is available for summarization

Persistence:
  Each memory item is serialized to a separate ``*.json`` file under the
  storage path (one file per item, named ``<item_id>.json``). These JSON
  files remain the CANONICAL durability/export format — they hold the full
  ``MemoryItem`` (content, metadata, embedding). When chromadb is
  installed, a Chroma persistent collection under ``<storage_path>/chroma``
  is maintained as a derived vector INDEX (embeddings + filter metadata
  only, no content); it is re-synced from the JSON files on startup, so the
  JSON files alone are sufficient to rebuild state. Vector search and
  near-duplicate detection go through Chroma when active, avoiding the
  O(n) Python cosine scan and O(n²) pairwise consolidation.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from model_harness.memory.store_base import MemoryStore
from model_harness.memory.dtos import (
    ADMISSION_COMMITTED,
    DEFAULT_MIN_SIMILARITY,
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
        min_similarity: Minimum cosine similarity for a semantic hit to be
            returned; lower-scoring results are dropped so unrelated queries
            can validly return no memories. (Chroma cosine distance d is
            converted as similarity = 1 - d.)
        use_vector_db: Maintain a ChromaDB vector index (under
            ``<storage_path>/chroma``) for search/consolidation when
            chromadb is importable. Defaults to True; silently falls back
            to the in-memory index when chromadb is unavailable. The index
            is only opened when an ``embedding_provider`` is configured —
            without an embedder no vectors are ever produced, so the index
            would be dead weight (and holds OS file locks on Windows).
    """

    def __init__(
        self,
        storage_path: str = "data/memory/ltm",
        embedding_provider: Optional[EmbeddingProvider] = None,
        summarization_model_id: str = "glm-5.2",
        context_summary_threshold: int = 5000,
        harness: Optional[Any] = None,
        embedding_dim: int = 384,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
        use_vector_db: bool = True,
    ):
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self.summarization_model_id = summarization_model_id
        self.context_summary_threshold = context_summary_threshold
        self.harness = harness
        self._embedder = embedding_provider
        self._fallback_dim = embedding_dim
        self.min_similarity = min_similarity

        # In-memory store: id -> MemoryItem
        self._store: dict[str, MemoryItem] = {}
        # In-memory index: id -> embedding vector
        self._indices: dict[str, list[float]] = {}

        # ChromaDB vector index (derived; None when unavailable/disabled)
        self._chroma: Any = None
        self._chroma_client: Any = None

        # Load existing items from disk
        self._load_from_disk()

        if use_vector_db and self._embedder is not None:
            self._init_vector_db()

    def close(self) -> None:
        """Release the ChromaDB client (drops OS file locks on the index).

        Safe to call multiple times. The JSON files (canonical store) are
        unaffected. Call before deleting ``storage_path`` on Windows.
        """
        client = self._chroma_client
        self._chroma = None
        self._chroma_client = None
        if client is not None:
            try:
                client.close()
            except Exception as e:
                logger.debug("LTM Chroma client close failed: %s", e)

    def __del__(self):  # best-effort lock release on GC
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # Vector DB (ChromaDB index; JSON files stay canonical)
    # ------------------------------------------------------------------ #

    def _init_vector_db(self) -> None:
        """Initialize the ChromaDB vector index and sync it from disk.

        Any failure (chromadb not installed, DB error) leaves
        ``self._chroma`` as None and the store uses the in-memory index.
        """
        try:
            import chromadb

            self._chroma_client = chromadb.PersistentClient(
                path=str(self.storage_path / "chroma"),
                settings=chromadb.Settings(anonymized_telemetry=False),
            )
            self._chroma = self._chroma_client.get_or_create_collection(
                name="ltm",
                metadata={"hnsw:space": "cosine"},
            )
            # Re-sync the index from the canonical JSON files so an
            # empty/stale collection recovers the stored vectors.
            for item_id, emb in self._indices.items():
                item = self._store.get(item_id)
                if item is not None:
                    self._chroma_upsert(item, emb)
            logger.info(
                "LTM ChromaDB index active at %s (%d vectors)",
                self.storage_path / "chroma",
                len(self._indices),
            )
        except Exception as e:
            self._chroma = None
            self._chroma_client = None
            logger.debug(
                "LTM ChromaDB index unavailable, using in-memory index: %s", e
            )

    @staticmethod
    def _chroma_metadata(item: MemoryItem) -> dict:
        """Filter metadata stored alongside the vector in Chroma."""
        return {
            "agent_id": item.agent_id or "",
            "session_id": item.session_id or "",
            "user_id": item.user_id or "",
            "importance": float(item.importance),
            "timestamp": item.timestamp.isoformat(),
        }

    def _chroma_upsert(self, item: MemoryItem, embedding: list[float]) -> None:
        """Upsert one vector into the Chroma index (best-effort)."""
        if self._chroma is None or not embedding:
            return
        try:
            self._chroma.upsert(
                ids=[item.id],
                embeddings=[embedding],
                metadatas=[self._chroma_metadata(item)],
            )
        except Exception as e:
            logger.warning("LTM Chroma upsert failed for %s: %s", item.id, e)

    def _chroma_delete(self, item_id: str) -> None:
        """Remove one vector from the Chroma index (best-effort)."""
        if self._chroma is None:
            return
        try:
            self._chroma.delete(ids=[item_id])
        except Exception as e:
            logger.warning("LTM Chroma delete failed for %s: %s", item_id, e)

    @staticmethod
    def _chroma_where(query: MemoryQuery) -> Optional[dict]:
        """Build a Chroma ``where`` filter from a MemoryQuery."""
        conditions: list[dict] = []
        if query.agent_id:
            conditions.append({"agent_id": query.agent_id})
        if query.session_id:
            conditions.append({"session_id": query.session_id})
        if query.user_id:
            conditions.append({"user_id": query.user_id})
        if query.min_importance > 0:
            conditions.append({"importance": {"$gte": query.min_importance}})
        if query.start_time:
            conditions.append(
                {"timestamp": {"$gte": query.start_time.isoformat()}}
            )
        if query.end_time:
            conditions.append(
                {"timestamp": {"$lte": query.end_time.isoformat()}}
            )
        if not conditions:
            return None
        if len(conditions) == 1:
            return conditions[0]
        return {"$and": conditions}

    @property
    def vector_backend(self) -> str:
        """Active vector backend: "chroma" or "memory"."""
        return "chroma" if self._chroma is not None else "memory"

    @property
    def embedding_degraded(self) -> bool:
        """True when semantic search would run in degraded (keyword) mode."""
        if self._embedder is None:
            return True
        return bool(getattr(self._embedder, "degraded", False))

    def _load_from_disk(self) -> None:
        """Load all persisted items from JSON files."""
        loaded = 0
        for filepath in self.storage_path.glob("*.json"):
            try:
                raw = filepath.read_bytes()
                if not raw.strip():
                    logger.warning("Skipping empty LTM file: %s", filepath)
                    continue
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    # Tolerate stray cp1252 bytes (e.g. smart dashes) from
                    # non-UTF-8 writers rather than dropping the memory.
                    text = raw.decode("cp1252")
                data = json.loads(text)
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

        # Generate embedding if missing. On failure the item is stored
        # WITHOUT an embedding (M4: no silent [0.0]*dim zero-vectors) —
        # it stays readable and keyword-searchable but is excluded from
        # vector search instead of polluting the index.
        if not item.embedding:
            if self._embedder:
                try:
                    item.embedding = await self._embedder.embed(item.content)
                except Exception as e:
                    logger.warning(
                        "LTM embedding generation failed for %s; storing "
                        "without a vector: %s",
                        item.id,
                        e,
                    )
                    item.embedding = None

        self._store[item.id] = item
        if item.embedding:
            self._indices[item.id] = item.embedding
            self._chroma_upsert(item, item.embedding)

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
        - Candidate memories are excluded unless
          ``query.include_candidates`` is True (verification-gated
          admission; admin views opt in).
        """
        include_candidates = getattr(query, "include_candidates", False)

        # Collect candidates with filtering
        candidates: list[MemoryItem] = []
        for item in self._store.values():
            if not include_candidates and item.admission != ADMISSION_COMMITTED:
                continue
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

                # Chroma path: ANN query against the vector index instead
                # of an O(n) Python cosine scan.
                if self._chroma is not None:
                    try:
                        kwargs: dict[str, Any] = {
                            "query_embeddings": [query_emb],
                            "n_results": max(1, query.top_k),
                            "include": ["distances"],
                        }
                        where = self._chroma_where(query)
                        if where:
                            kwargs["where"] = where
                        result = self._chroma.query(**kwargs)
                        ids = (result.get("ids") or [[]])[0]
                        distances = (result.get("distances") or [[]])[0]
                        # Cosine space: distance d = 1 - cosine_similarity.
                        # Drop hits below the minimum similarity cutoff so
                        # unrelated queries return no memories. The Chroma
                        # filter metadata does not carry ``admission``, so
                        # gate candidates here against the canonical store.
                        hits = [
                            (self._store[i], 1.0 - dist)
                            for i, dist in zip(ids, distances)
                            if i in self._store
                            and (1.0 - dist) >= self.min_similarity
                            and (
                                include_candidates
                                or self._store[i].admission
                                == ADMISSION_COMMITTED
                            )
                        ]
                        # Attach the similarity so MemoryManager.recall can
                        # rerank across tiers (transient; not persisted).
                        top = hits[: query.top_k]
                        for item, sim in top:
                            item.score = sim
                        return [item for item, _ in top]
                    except Exception as e:
                        logger.warning(
                            "LTM Chroma query failed, using in-memory "
                            "scan: %s",
                            e,
                        )

                # In-memory fallback: O(n) cosine scan over candidates
                scored: list[tuple[float, MemoryItem]] = []
                for item in candidates:
                    emb = self._indices.get(item.id)
                    if emb:
                        sim = cosine_similarity(query_emb, emb)
                        if sim >= self.min_similarity:
                            scored.append((sim, item))

                scored.sort(key=lambda x: x[0], reverse=True)
                top = scored[: query.top_k]
                for sim, item in top:
                    item.score = sim
                return [item for _, item in top]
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
                self._chroma_upsert(item, item.embedding)
            except Exception:
                pass
        self._persist(item)
        return True

    async def delete(self, item_id: str) -> bool:
        if item_id not in self._store:
            return False
        del self._store[item_id]
        self._indices.pop(item_id, None)
        self._chroma_delete(item_id)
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

    async def list_candidates(self) -> list[MemoryItem]:
        """Return all uncommitted (candidate) memories, most recent first.

        Admin-only view: candidates are invisible to normal search/recall
        until committed.
        """
        items = [
            item
            for item in self._store.values()
            if item.admission != ADMISSION_COMMITTED
        ]
        items.sort(key=lambda x: x.timestamp, reverse=True)
        return items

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
    # Consolidation
    # ------------------------------------------------------------------ #

    async def consolidate(
        self,
        similarity_threshold: float = 0.85,
        min_importance: float = 0.1,
        max_age_days: int = 30,
    ) -> dict:
        """Periodic consolidation: merge similar memories, prune low-importance.

        Near-duplicate detection goes through the Chroma ANN index when
        active (one nearest-neighbour query per item); otherwise it falls
        back to the O(n²) in-memory pairwise scan.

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
            if self._chroma is not None:
                merged = await self._merge_near_duplicates_chroma(
                    similarity_threshold
                )
            else:
                merged = await self._merge_near_duplicates_scan(
                    similarity_threshold
                )

        logger.info(
            "LTM consolidation complete: pruned=%d, merged=%d", pruned, merged
        )
        return {"pruned": pruned, "merged": merged}

    async def _merge_near_duplicates_chroma(
        self, similarity_threshold: float
    ) -> int:
        """Merge near-duplicates using the Chroma index (P2).

        One ANN query per item (nearest neighbour besides itself) instead
        of the O(n²) pairwise Python scan. Cosine space → distance is
        ``1 - cosine_similarity``.
        """
        merged = 0
        for item_id in list(self._store.keys()):
            if item_id not in self._store:
                continue
            emb = self._indices.get(item_id)
            if not emb:
                continue
            try:
                result = self._chroma.query(
                    query_embeddings=[emb],
                    n_results=2,
                    include=["distances"],
                )
            except Exception as e:
                logger.warning("LTM Chroma consolidate query failed: %s", e)
                break
            ids = (result.get("ids") or [[]])[0]
            distances = (result.get("distances") or [[]])[0]
            for other_id, dist in zip(ids, distances):
                if other_id == item_id or other_id not in self._store:
                    continue
                sim = 1.0 - dist
                if sim >= similarity_threshold:
                    await self._merge_pair(item_id, other_id)
                    merged += 1
                break  # only the nearest neighbour is a merge candidate
        return merged

    async def _merge_near_duplicates_scan(
        self, similarity_threshold: float
    ) -> int:
        """Merge near-duplicates via the O(n²) in-memory pairwise scan.

        Used only when the Chroma index is unavailable.
        """
        merged = 0
        item_ids = list(self._store.keys())
        for i in range(len(item_ids)):
            if item_ids[i] not in self._store:
                continue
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
                    await self._merge_pair(item_ids[i], item_ids[j])
                    merged += 1
        return merged

    async def _merge_pair(self, keep_id: str, drop_id: str) -> None:
        """Merge ``drop_id`` into ``keep_id``: keep higher importance,
        sum access counts, persist, and delete the duplicate."""
        item_a = self._store[keep_id]
        item_b = self._store[drop_id]
        if item_b.importance > item_a.importance:
            item_a.importance = item_b.importance
        item_a.access_count += item_b.access_count
        self._persist(item_a)
        if item_a.embedding:
            self._chroma_upsert(item_a, item_a.embedding)
        await self.delete(drop_id)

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
