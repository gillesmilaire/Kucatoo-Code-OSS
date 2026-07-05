"""
Memory Manager (Phase 4) — Central orchestrator for all three memory tiers.

Responsibilities:
  1. Multi-tier write: store memories across STM/MTM/LTM based on importance
  2. Cross-tier recall: merge results from all tiers, deduplicated
  3. Context summarization: build compressed context for prompt injection
  4. Cascade promotion: STM→MTM→LTM based on importance and access patterns
  5. Session lifecycle: clear all tiers for a session
  6. Tier-direct operations: write/read/search in a specific tier

Usage:
    manager = MemoryManager()
    await manager.remember("User asked about Python", importance=0.7)
    results = await manager.recall("Python", top_k=5)
    context = await manager.summarize_context(max_tokens=4000)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from model_harness.memory.base import MemoryStore
from model_harness.memory.dtos import MemoryItem, MemoryQuery, MemoryTier
from model_harness.memory.ltm import LTMStore
from model_harness.memory.mtm import MTMStore
from model_harness.memory.stm import STMStore

logger = logging.getLogger(__name__)

_TIER_STORE_MAP = {
    MemoryTier.STM: "stm",
    MemoryTier.MTM: "mtm",
    MemoryTier.LTM: "ltm",
}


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

    # ──────────────────────────────────────────────────────────────
    # Tier routing helpers
    # ──────────────────────────────────────────────────────────────

    def _store_for_tier(self, tier: MemoryTier) -> MemoryStore:
        """Return the MemoryStore instance for the given tier."""
        attr = _TIER_STORE_MAP.get(tier)
        if attr is None:
            raise ValueError(f"Unknown tier: {tier!r}")
        return getattr(self, attr)

    # ──────────────────────────────────────────────────────────────
    # Write: remember()
    # ──────────────────────────────────────────────────────────────

    async def remember(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
        tier: MemoryTier = MemoryTier.AUTO,
    ) -> str:
        """Store a memory across tiers based on importance and tier strategy.

        Tier routing (AC-4.16):
          - AUTO: STM always + MTM always + LTM if importance >= threshold
          - STM:  Only short-term memory
          - MTM:  Only medium-term memory
          - LTM:  Only long-term memory

        Returns the memory item ID (from STM for AUTO, or the target tier).
        """
        item = MemoryItem(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata or {},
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

    # ──────────────────────────────────────────────────────────────
    # Read: recall()
    # ──────────────────────────────────────────────────────────────

    async def recall(
        self,
        query: str,
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        min_importance: float = 0.0,
        tiers: Optional[list[MemoryTier]] = None,
    ) -> list[MemoryItem]:
        """Search across all memory tiers, merging and deduplicating results.

        Tiers are searched in parallel, results merged preferring STM > MTM > LTM
        (AC-4.17).

        Args:
            query:          Semantic search text.
            top_k:          Maximum results.
            agent_id:       Filter by agent.
            session_id:     Filter by session.
            user_id:        Filter by user.
            min_importance: Filter items below this importance.
            tiers:          Restrict search to specific tiers (default: all).
        """
        query_obj = MemoryQuery(
            text=query,
            top_k=top_k,
            min_importance=min_importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
        )

        # Determine which tiers to search
        search_tiers = tiers or [
            MemoryTier.STM,
            MemoryTier.MTM,
            MemoryTier.LTM,
        ]

        # Search all requested tiers in parallel
        tasks: list[asyncio.Future] = []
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

        # Merge with dedup: prefer STM > MTM > LTM
        seen_ids: set[str] = set()
        merged: list[MemoryItem] = []

        for tier_name, result in zip(tier_names, tier_results):
            if isinstance(result, Exception):
                logger.warning("Memory recall from %s failed: %s", tier_name, result)
                continue
            for item in result:
                if item.id not in seen_ids:
                    seen_ids.add(item.id)
                    merged.append(item)
                if len(merged) >= top_k:
                    break
            if len(merged) >= top_k:
                break

        return merged[:top_k]

    # ──────────────────────────────────────────────────────────────
    # Context building: summarize_context()
    # ──────────────────────────────────────────────────────────────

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

    # ──────────────────────────────────────────────────────────────
    # Read single item
    # ──────────────────────────────────────────────────────────────

    async def read(
        self,
        item_id: str,
        tier: MemoryTier = MemoryTier.AUTO,
    ) -> Optional[MemoryItem]:
        """Retrieve a specific memory item from the specified tier.

        For AUTO, searches all tiers in order: STM → MTM → LTM.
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

    # ──────────────────────────────────────────────────────────────
    # Update
    # ──────────────────────────────────────────────────────────────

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
            stores_to_try = [self._store_for_tier(tier)]
        else:
            stores_to_try = [self.stm, self.mtm, self.ltm]

        any_updated = False
        for store in stores_to_try:
            updated = await store.update(item_id, updates)
            any_updated = any_updated or updated
        return any_updated

    # ──────────────────────────────────────────────────────────────
    # Delete: forget()
    # ──────────────────────────────────────────────────────────────

    async def forget(self, item_id: str) -> bool:
        """Delete a memory from all tiers.

        Returns True if deleted from at least one tier.
        """
        stm_result = await self.stm.delete(item_id)
        mtm_result = await self.mtm.delete(item_id)
        ltm_result = await self.ltm.delete(item_id)
        return stm_result or mtm_result or ltm_result

    # ──────────────────────────────────────────────────────────────
    # Session lifecycle
    # ──────────────────────────────────────────────────────────────

    async def clear_session(self, session_id: str) -> None:
        """Clear all memories for a specific session across all tiers."""
        await asyncio.gather(
            self.stm.clear(session_id=session_id),
            self.mtm.clear(session_id=session_id),
            self.ltm.clear(session_id=session_id),
        )

    async def clear_all(self) -> None:
        """Clear ALL memories across all tiers.

        ⚠️ Destructive operation — use with caution.
        """
        await asyncio.gather(
            self.stm.clear(),
            self.mtm.clear(),
            self.ltm.clear(),
        )

    # ──────────────────────────────────────────────────────────────
    # Cascade promotion (AC-4.18)
    # ──────────────────────────────────────────────────────────────

    async def _check_promotion(self, item_id: str) -> None:
        """Check if an item should be promoted to a higher tier.

        - STM item with importance >= threshold → ensure in MTM
        - MTM item with access_count >= threshold → promote to LTM
        """
        # Check STM → MTM promotion
        stm_item = await self.stm.read(item_id)
        if stm_item and stm_item.importance >= self.promotion_threshold:
            mtm_item = await self.mtm.read(item_id)
            if not mtm_item:
                await self.mtm.write(stm_item)
                logger.debug("Promoted item %s: STM → MTM", item_id)

        # Check MTM → LTM promotion
        mtm_item = await self.mtm.read(item_id)
        if (
            mtm_item
            and mtm_item.access_count >= self.ltm_access_threshold
        ):
            ltm_item = await self.ltm.read(item_id)
            if not ltm_item:
                await self.ltm.write(mtm_item)
                logger.debug("Promoted item %s: MTM → LTM", item_id)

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

    # ──────────────────────────────────────────────────────────────
    # Advanced tier-direct operations
    # (used by MemorySystems facade / system.py)
    # ──────────────────────────────────────────────────────────────

    async def consolidate(self) -> dict:
        """Run periodic maintenance: prune low-importance, consolidate LTM.

        Delegates to LTM's consolidate() which merges similar memories
        and prunes old low-importance items.

        Returns a summary dict with counts.
        """
        # LTM has the full consolidate implementation
        if hasattr(self.ltm, "consolidate"):
            return await self.ltm.consolidate()

        # Fallback if LTM doesn't support consolidation yet
        logger.warning("LTM does not support consolidate(); skipping")
        return {"pruned": 0, "merged": 0}

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory from one tier to another.

        Reads the item from ``from_tier`` and writes it to ``to_tier``.
        The original is NOT deleted — call ``forget()`` on the source tier
        if a move is desired.

        Returns True if the item was found and promoted.
        """
        source = self._store_for_tier(from_tier)
        target = self._store_for_tier(to_tier)

        item = await source.read(item_id)
        if not item:
            logger.warning(
                "promote: item %s not found in %s", item_id, from_tier.value
            )
            return False

        await target.write(item)
        logger.info(
            "Promoted item %s: %s → %s",
            item_id,
            from_tier.value,
            to_tier.value,
        )
        return True

    async def write_tier(
        self,
        item: MemoryItem,
        tier: MemoryTier,
    ) -> str:
        """Write a MemoryItem directly to a specific tier.

        Returns the item ID.
        """
        store = self._store_for_tier(tier)
        return await store.write(item)

    async def read_tier(
        self,
        item_id: str,
        tier: MemoryTier,
    ) -> Optional[MemoryItem]:
        """Read directly from a specific tier."""
        store = self._store_for_tier(tier)
        return await store.read(item_id)

    async def search_tier(
        self,
        query: MemoryQuery,
        tier: MemoryTier,
    ) -> list[MemoryItem]:
        """Search directly in a specific tier."""
        store = self._store_for_tier(tier)
        return await store.search(query)

    # ──────────────────────────────────────────────────────────────
    # Status / stats
    # ──────────────────────────────────────────────────────────────

    def status(self) -> dict:
        """Return a summary of memory system status (synchronous)."""
        return {
            "stm": {
                "size": self.stm.size if hasattr(self.stm, "size") else -1,
                "token_count": (
                    self.stm.token_count
                    if hasattr(self.stm, "token_count")
                    else -1
                ),
            },
            "mtm": {
                "count": self.mtm.count if hasattr(self.mtm, "count") else -1,
            },
            "ltm": {
                "count": self.ltm.count if hasattr(self.ltm, "count") else -1,
            },
            "promotion_threshold": self.promotion_threshold,
            "ltm_access_threshold": self.ltm_access_threshold,
        }

    async def stats(self) -> dict:
        """Async stats for the MemorySystems facade.

        Returns a dict with per-tier item counts and configuration.
        """
        s = self.status()
        return {
            "stm_items": s["stm"]["size"],
            "stm_tokens": s["stm"]["token_count"],
            "mtm_items": s["mtm"]["count"],
            "ltm_items": s["ltm"]["count"],
            "promotion_threshold": s["promotion_threshold"],
            "ltm_access_threshold": s["ltm_access_threshold"],
        }
