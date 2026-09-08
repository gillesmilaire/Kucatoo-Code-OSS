"""
Memory Manager (Phase 4) - Central orchestrator for all three memory tiers.

Responsibilities:
  1. Multi-tier write: store memories across STM/MTM/LTM based on importance
  2. Cross-tier recall: merge results from all tiers, deduplicated
  3. Context summarization: build compressed context for prompt injection
  4. Cascade promotion: STM->MTM->LTM based on importance and access patterns
  5. Session lifecycle: clear all tiers for a session
  6. Advanced ops: tier-specific read/write/search, consolidation, promotion

Usage:
    manager = MemoryManager()
    await manager.remember("User asked about Python", importance=0.7)
    results = await manager.recall("Python", top_k=5)
    context = await manager.summarize_context(max_tokens=4000)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from model_harness.memory.store_base import MemoryStore
from model_harness.memory.dtos import (
    ADMISSION_COMMITTED,
    MemoryItem,
    MemoryQuery,
    MemoryTier,
)
from model_harness.memory.ltm import LTMStore
from model_harness.memory.mtm import MTMStore
from model_harness.memory.stm import STMStore

logger = logging.getLogger(__name__)

# Mapping from MemoryTier enum to the store attribute name
_TIER_STORE_MAP: dict[MemoryTier, str] = {
    MemoryTier.STM: "stm",
    MemoryTier.MTM: "mtm",
    MemoryTier.LTM: "ltm",
}

# Tier preference for rerank tie-breaks (AC-4.17: STM > MTM > LTM).
_TIER_RANK = {"stm": 0, "mtm": 1, "ltm": 2}

# Score assigned to unscored hits (keyword/recency matches, score=-1):
# a mid-high band — above the 0.30 min-similarity cutoff weak semantic
# hits typically land near, below genuinely strong semantic matches. This
# keeps the recency preference for mediocre matches while letting a
# strongly relevant LTM hit outrank an unmeasured STM substring hit.
DEFAULT_KEYWORD_SCORE = 0.55


def _rerank_tier_results(
    tier_hits: dict[str, list[MemoryItem]], top_k: int
) -> list[MemoryItem]:
    """Merge per-tier search hits into one relevance-ranked list.

    Cross-tier rerank (§3.1 of the 2026-08-15 opportunities plan):

    - Scored hits (cosine similarity attached by the stores' semantic
      paths) rank by raw score. MTM and LTM share one embedder in the
      factory wiring, so their cosine scores are directly comparable;
      unscored hits (keyword/recency, e.g. STM substring search) take
      ``DEFAULT_KEYWORD_SCORE``.
    - Ties break by tier preference (STM > MTM > LTM, preserving
      AC-4.17's intent), then by original within-tier order.
    - Duplicate ids are dropped (first occurrence wins, i.e. the
      higher-preference tier keeps the item, as before).
    - Every tier contributes candidates before the cut (the old merge
      filled in tier order and broke at ``top_k``, so lower tiers could
      be masked entirely).

    Effect: a 0.95-similarity LTM hit now outranks a 0.31-similarity MTM
    hit (and an unmeasured STM keyword hit) instead of being buried,
    while equal scores still respect the tier order.
    """
    seen_ids: set[str] = set()
    ranked: list[tuple[float, int, int, MemoryItem]] = []

    for tier_name in ("stm", "mtm", "ltm"):
        hits = tier_hits.get(tier_name) or []
        if not hits:
            continue
        tier_rank = _TIER_RANK.get(tier_name, len(_TIER_RANK))
        for seq, item in enumerate(hits):
            if item.id in seen_ids:
                continue
            seen_ids.add(item.id)
            score = (
                item.score if item.score >= 0 else DEFAULT_KEYWORD_SCORE
            )
            ranked.append((score, tier_rank, seq, item))

    ranked.sort(key=lambda t: (-t[0], t[1], t[2]))
    return [item for _, _, _, item in ranked[:top_k]]


class MemoryManager:
    """Central orchestrator for all three memory tiers.

    Args:
        stm: Short-term memory store (in-memory ring buffer).
        mtm: Medium-term memory store (SQLite + embeddings).
        ltm: Long-term memory store (vector + summarization).
        promotion_threshold: Importance above which items cascade to MTM/LTM.
        ltm_access_threshold: Access count above which MTM items promote to LTM.
    """

    def __init__(
        self,
        stm: Optional[MemoryStore] = None,
        mtm: Optional[MemoryStore] = None,
        ltm: Optional[MemoryStore] = None,
        promotion_threshold: float = 0.7,
        ltm_access_threshold: int = 5,
    ):
        self.stm: MemoryStore = stm or STMStore()
        self.mtm: MemoryStore = mtm or MTMStore()
        self.ltm: MemoryStore = ltm or LTMStore()
        self.promotion_threshold = promotion_threshold
        self.ltm_access_threshold = ltm_access_threshold

    # ------------------------------------------------------------------ #
    # Tier routing helpers
    # ------------------------------------------------------------------ #

    def _get_store(self, tier: MemoryTier) -> MemoryStore:
        """Return the MemoryStore for the given tier."""
        attr = _TIER_STORE_MAP.get(tier)
        if attr is None:
            raise ValueError(f"Unknown memory tier: {tier!r}")
        return getattr(self, attr)

    # ------------------------------------------------------------------ #
    # Write: remember()
    # ------------------------------------------------------------------ #

    async def remember(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
        tier: MemoryTier = MemoryTier.AUTO,
        admission: str = ADMISSION_COMMITTED,
    ) -> str:
        """Store a memory across tiers based on importance and tier strategy.

        Tier routing (AC-4.16):
          - AUTO: STM always + MTM always + LTM if importance >= threshold
          - STM:  Only short-term memory
          - MTM:  Only medium-term memory
          - LTM:  Only long-term memory

        Admission (verification-gated admission):
          - "committed" (default): immediately retrievable via recall().
          - "candidate": written to the tiers but invisible to recall() /
            context injection until promoted via commit(). Call-site policy:
            only agent/run-produced memories without verifier-class
            evidence should pass "candidate"; explicit user remembers and
            evidence-backed runs keep the default.

        Returns the memory item ID (from STM for AUTO, or the target tier).
        """
        item = MemoryItem(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata or {},
            admission=admission,
        )

        if tier == MemoryTier.STM:
            return await self.stm.write(item)
        elif tier == MemoryTier.MTM:
            return await self.mtm.write(item)
        elif tier == MemoryTier.LTM:
            return await self.ltm.write(item)

        # AUTO: Write to all relevant tiers
        # STM (fast, in-memory)
        stm_id = await self.stm.write(item)
        item.id = stm_id

        # MTM (persistent within session)
        await self.mtm.write(item)

        # LTM if important enough (cascade promotion, AC-4.18)
        if importance >= self.promotion_threshold:
            await self.ltm.write(item)

        return stm_id

    # ------------------------------------------------------------------ #
    # Tier-specific write/read/search
    # ------------------------------------------------------------------ #

    async def write_tier(self, item: MemoryItem, tier: MemoryTier) -> str:
        """Write a MemoryItem directly to a specific tier.

        Returns the item ID from the target store.
        """
        store = self._get_store(tier)
        return await store.write(item)

    async def read_tier(
        self, item_id: str, tier: MemoryTier
    ) -> Optional[MemoryItem]:
        """Read a memory item directly from a specific tier."""
        store = self._get_store(tier)
        return await store.read(item_id)

    async def search_tier(
        self, query: MemoryQuery, tier: MemoryTier
    ) -> list[MemoryItem]:
        """Search directly within a specific tier."""
        store = self._get_store(tier)
        return await store.search(query)

    # ------------------------------------------------------------------ #
    # Read: recall()
    # ------------------------------------------------------------------ #

    async def recall(
        self,
        query: str,
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        min_importance: float = 0.0,
        tiers: Optional[list[MemoryTier]] = None,
        include_candidates: bool = False,
    ) -> list[MemoryItem]:
        """Search across all memory tiers, merging and deduplicating results.

        Tiers are searched in parallel, then merged by cross-tier rerank
        (§3.1 of the 2026-08-15 opportunities plan): hits rank by their
        attached similarity score (keyword hits take a mid-band default),
        tier preference (STM > MTM > LTM, AC-4.17) breaks ties, and every
        tier contributes candidates before the ``top_k`` cut — so a
        strongly relevant LTM hit is no longer masked by weak STM/MTM
        matches, while equal-score results still respect the tier order.

        Candidate (uncommitted) memories are excluded unless
        ``include_candidates=True`` — that flag is for admin views only,
        not for prompt injection.
        """
        query_obj = MemoryQuery(
            text=query,
            top_k=top_k,
            min_importance=min_importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            include_candidates=include_candidates,
        )

        # Determine which tiers to search
        search_tiers = tiers or [
            MemoryTier.STM,
            MemoryTier.MTM,
            MemoryTier.LTM,
        ]

        # Search all requested tiers in parallel
        tasks: list = []
        tier_names: list[str] = []
        if MemoryTier.STM in search_tiers:
            tasks.append(self.stm.search(query_obj))
            tier_names.append("stm")
        if MemoryTier.MTM in search_tiers:
            tasks.append(self.mtm.search(query_obj))
            tier_names.append("mtm")
        if MemoryTier.LTM in search_tiers:
            tasks.append(self.ltm.search(query_obj))
            tier_names.append("ltm")

        tier_results = await asyncio.gather(*tasks, return_exceptions=True)

        tier_hits: dict[str, list[MemoryItem]] = {}
        for tier_name, result in zip(tier_names, tier_results):
            if isinstance(result, Exception):
                logger.warning(
                    "Memory recall from %s failed: %s", tier_name, result
                )
                continue
            tier_hits[tier_name] = list(result or [])

        return _rerank_tier_results(tier_hits, top_k)

    # ------------------------------------------------------------------ #
    # Context building: summarize_context()
    # ------------------------------------------------------------------ #

    async def summarize_context(self, max_tokens: int = 4000) -> str:
        """Build a summarized context string for agent prompt injection.

        Combines:
          1. Recent STM context (up to half the token budget)
          2. Important MTM memories (top-5 by importance)

        This is the core of the token savings mechanism (AC-4.20).
        """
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

        parts: list[str] = []
        if stm_context:
            parts.append(f"=== Recent Context ===\n{stm_context}")
        if mtm_context:
            parts.append(f"=== Key Memories ===\n{mtm_context}")

        return "\n\n".join(parts)

    # ------------------------------------------------------------------ #
    # Read single item
    # ------------------------------------------------------------------ #

    async def read(
        self,
        item_id: str,
        tier: MemoryTier = MemoryTier.AUTO,
    ) -> Optional[MemoryItem]:
        """Retrieve a specific memory item from the specified tier.

        For AUTO, searches all tiers in order: STM then MTM then LTM.
        """
        if tier == MemoryTier.STM:
            return await self.stm.read(item_id)
        elif tier == MemoryTier.MTM:
            return await self.mtm.read(item_id)
        elif tier == MemoryTier.LTM:
            return await self.ltm.read(item_id)

        # AUTO: try all tiers
        for store in [self.stm, self.mtm, self.ltm]:
            item = await store.read(item_id)
            if item:
                return item
        return None

    # ------------------------------------------------------------------ #
    # Update
    # ------------------------------------------------------------------ #

    async def update(
        self,
        item_id: str,
        updates: dict,
        tier: MemoryTier = MemoryTier.AUTO,
    ) -> bool:
        """Update a memory item's fields.

        For AUTO, attempts all tiers. Returns True if any succeeded.
        """
        if tier != MemoryTier.AUTO:
            stores = {
                MemoryTier.STM: [self.stm],
                MemoryTier.MTM: [self.mtm],
                MemoryTier.LTM: [self.ltm],
            }
            stores_to_try = stores.get(tier, [])
        else:
            stores_to_try = [self.stm, self.mtm, self.ltm]

        any_updated = False
        for store in stores_to_try:
            updated = await store.update(item_id, updates)
            any_updated = any_updated or updated
        return any_updated

    # ------------------------------------------------------------------ #
    # Verification-gated admission: commit()
    # ------------------------------------------------------------------ #

    async def commit(self, item_id: str) -> bool:
        """Promote a candidate memory to committed, across all tiers.

        The same item ID may live in several tiers (AUTO routing), so the
        update is applied everywhere the item exists. Returns True if the
        item was found and committed in at least one tier; False if the ID
        is unknown everywhere.
        """
        any_committed = False
        for store in [self.stm, self.mtm, self.ltm]:
            item = await store.read(item_id)
            if item is None:
                continue
            if item.admission != ADMISSION_COMMITTED:
                await store.update(
                    item_id, {"admission": ADMISSION_COMMITTED}
                )
            any_committed = True
        return any_committed

    async def list_candidates(self) -> list[MemoryItem]:
        """List all uncommitted (candidate) memories across tiers.

        Admin view; deduplicated by ID (AUTO routing can put the same
        item in STM + MTM + LTM).
        """
        seen: set[str] = set()
        out: list[MemoryItem] = []
        for store in [self.stm, self.mtm, self.ltm]:
            if not hasattr(store, "list_candidates"):
                continue
            for item in await store.list_candidates():
                if item.id not in seen:
                    seen.add(item.id)
                    out.append(item)
        return out

    # ------------------------------------------------------------------ #
    # Delete: forget()
    # ------------------------------------------------------------------ #

    async def forget(self, item_id: str) -> bool:
        """Delete a memory from all tiers.

        Returns True if deleted from at least one tier.
        """
        stm_result = await self.stm.delete(item_id)
        mtm_result = await self.mtm.delete(item_id)
        ltm_result = await self.ltm.delete(item_id)
        return stm_result or mtm_result or ltm_result

    # ------------------------------------------------------------------ #
    # Session lifecycle
    # ------------------------------------------------------------------ #

    async def clear_session(self, session_id: str) -> None:
        """Clear all memories for a specific session across all tiers."""
        await asyncio.gather(
            self.stm.clear(session_id=session_id),
            self.mtm.clear(session_id=session_id),
            self.ltm.clear(session_id=session_id),
        )

    async def clear_all(self) -> None:
        """Clear ALL memories across all tiers.

        WARNING: Destructive operation. Use with caution.
        """
        await asyncio.gather(
            self.stm.clear(),
            self.mtm.clear(),
            self.ltm.clear(),
        )

    # ------------------------------------------------------------------ #
    # Cascade promotion (AC-4.18)
    # ------------------------------------------------------------------ #

    async def _check_promotion(self, item_id: str) -> None:
        """Check if an item should be promoted to a higher tier.

        - STM item with importance >= threshold: ensure in MTM
        - MTM item with access_count >= threshold: promote to LTM
        """
        # Check STM -> MTM promotion
        stm_item = await self.stm.read(item_id)
        if stm_item and stm_item.importance >= self.promotion_threshold:
            mtm_item = await self.mtm.read(item_id)
            if not mtm_item:
                await self.mtm.write(stm_item)
                logger.debug("Promoted item %s: STM -> MTM", item_id)

        # Check MTM -> LTM promotion
        mtm_item = await self.mtm.read(item_id)
        if (
            mtm_item
            and mtm_item.access_count >= self.ltm_access_threshold
        ):
            ltm_item = await self.ltm.read(item_id)
            if not ltm_item:
                await self.ltm.write(mtm_item)
                logger.debug("Promoted item %s: MTM -> LTM", item_id)

    async def record_access(self, item_id: str) -> None:
        """Record an access event for a memory item and check for promotion.

        Increments access_count in MTM and triggers cascade promotion check.
        """
        # Increment access count in MTM
        mtm_item = await self.mtm.read(item_id)
        if mtm_item:
            new_count = mtm_item.access_count + 1
            await self.mtm.update(item_id, {"access_count": new_count})
            await self._check_promotion(item_id)

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory item from one tier to another.

        Reads the item from *from_tier*, writes it to *to_tier*.
        Returns True if the promotion succeeded.
        """
        if from_tier == to_tier:
            return True

        source_store = self._get_store(from_tier)
        dest_store = self._get_store(to_tier)

        item = await source_store.read(item_id)
        if item is None:
            logger.warning(
                "promote: item %s not found in %s", item_id, from_tier
            )
            return False

        await dest_store.write(item)
        logger.info(
            "promote: item %s moved %s -> %s", item_id, from_tier, to_tier
        )
        return True

    # ------------------------------------------------------------------ #
    # Consolidation
    # ------------------------------------------------------------------ #

    async def consolidate(self) -> dict:
        """Run periodic maintenance across all tiers.

        Currently delegates LTM consolidation (merge near-duplicates,
        prune low-importance items). STM and MTM use their own
        built-in eviction / TTL logic.

        Returns a summary dict with counts per tier.
        """
        results: dict[str, Any] = {}

        # LTM consolidation (delegates to LTMStore.consolidate)
        if hasattr(self.ltm, "consolidate"):
            ltm_result = await self.ltm.consolidate()
            results["ltm"] = ltm_result
        else:
            results["ltm"] = {"skipped": True}

        # Log summary
        logger.info("Memory consolidation complete: %s", results)
        return results

    # ------------------------------------------------------------------ #
    # Status / stats
    # ------------------------------------------------------------------ #

    async def status(self) -> dict:
        """Return a summary of memory system status.

        Alias for stats() - kept for backward compatibility.

        Previously declared ``def`` (not ``async def``) while delegating to
        the async ``stats()``, so callers received a coroutine instead of a
        dict (review finding H8). Now correctly async.
        """
        return await self.stats()

    async def stats(self) -> dict:
        """Return a summary of memory system status (async version).

        Called by MemorySystems.stats() and initialize().

        Includes the embedding health flags (M3/M5): ``embedding_degraded``
        is True when semantic recall is silently keyword-grade — either no
        embedder is configured or only the hash-based fallback engine is
        active.
        """
        embedder = (
            getattr(self, "_embedder", None)
            or getattr(self.ltm, "_embedder", None)
            or getattr(self.mtm, "embedder", None)
        )
        embedding_degraded = embedder is None or bool(
            getattr(embedder, "degraded", False)
        )
        return {
            "stm_items": (
                self.stm.size if hasattr(self.stm, "size") else -1
            ),
            "stm_token_count": (
                self.stm.token_count
                if hasattr(self.stm, "token_count")
                else -1
            ),
            "mtm_items": (
                self.mtm.count if hasattr(self.mtm, "count") else -1
            ),
            "ltm_items": (
                self.ltm.count if hasattr(self.ltm, "count") else -1
            ),
            "embedding_provider": (
                getattr(embedder, "active_provider", "none")
                if embedder
                else "none"
            ),
            "embedding_degraded": embedding_degraded,
            "ltm_vector_backend": getattr(self.ltm, "vector_backend", "unknown"),
            "promotion_threshold": self.promotion_threshold,
            "ltm_access_threshold": self.ltm_access_threshold,
        }
