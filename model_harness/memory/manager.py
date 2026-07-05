"""
MemoryManager (Phase 4) — Central orchestrator for all three memory tiers.

Routes writes to appropriate tiers, merges search results across tiers,
and provides a unified API for the rest of the harness.

Acceptance Criteria:
  - AC-4.16: Tier routing (STM/MTM/LTM)
  - AC-4.17: Cross-tier merge with deduplication
  - AC-4.18: Cascade promotion (high-importance STM → MTM, frequently accessed MTM → LTM)
  - AC-4.19: Write latency targets
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    MemoryTier,
    estimate_tokens,
)
from model_harness.memory.store_base import MemoryStore

logger = logging.getLogger(__name__)

# Promotion thresholds (AC-4.18)
MTM_PROMOTION_THRESHOLD = 0.7   # STM importance > 0.7 → promote to MTM
LTM_PROMOTION_THRESHOLD = 5      # MTM access_count >= 5 → promote to LTM


class MemoryManager:
    """Central orchestrator for STM, MTM, and LTM.

    Usage:
        manager = MemoryManager()
        await manager.remember("The API key is XYZ", importance=0.8)
        results = await manager.recall("API key")
    """

    def __init__(
        self,
        stm: Optional[MemoryStore] = None,
        mtm: Optional[MemoryStore] = None,
        ltm: Optional[MemoryStore] = None,
    ):
        self.stm = stm if stm is not None else _create_default_stm()
        self.mtm = mtm if mtm is not None else _create_default_mtm()
        self.ltm = ltm if ltm is not None else _create_default_ltm()
        logger.info(
            "MemoryManager initialized: STM=%s, MTM=%s, LTM=%s",
            type(self.stm).__name__,
            type(self.mtm).__name__,
            type(self.ltm).__name__,
        )

    # ──────────────────────────────────────────────────────────
    # Core operations
    # "remember" and "recall" are the two primary verbs
    # ──────────────────────────────────────────────────────────

    async def remember(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
    ) -> str:
        """Store a memory across tiers based on importance.

        - importance < 0.7: STM only
        - importance >= 0.7: STM + MTM (cascade promotion, AC-4.18)
        - importance >= 0.9: STM + MTM + LTM

        Returns the STM item ID (primary reference).
        """
        item = MemoryItem(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata or {},
        )

        # Always write to STM
        stm_id = await self.stm.write(item)
        item.id = stm_id

        # Cascade promotion to MTM (AC-4.18)
        if importance >= MTM_PROMOTION_THRESHOLD:
            try:
                await self.mtm.write(item)
            except Exception as e:
                logger.warning("MTM write failed during cascade: %s", e)

        # Cascade promotion to LTM for very high importance
        if importance >= 0.9:
            try:
                await self.ltm.write(item)
            except Exception as e:
                logger.warning("LTM write failed during cascade: %s", e)

        return stm_id

    async def recall(
        self,
        query: str,
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        min_importance: float = 0.0,
    ) -> list[MemoryItem]:
        """Search across all memory tiers, merging results.

        Priority: STM > MTM > LTM (prefer recent in-session memories).
        Deduplication by content hash (first N characters).
        """
        query_obj = MemoryQuery(
            text=query,
            top_k=top_k,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            min_importance=min_importance,
        )

        # Search all tiers in parallel
        stm_results, mtm_results, ltm_results = await asyncio.gather(
            self._safe_search(self.stm, query_obj),
            self._safe_search(self.mtm, query_obj),
            self._safe_search(self.ltm, query_obj),
            return_exceptions=True,
        )

        # Convert exceptions to empty lists
        stm_results = stm_results if isinstance(stm_results, list) else []
        mtm_results = mtm_results if isinstance(mtm_results, list) else []
        ltm_results = ltm_results if isinstance(ltm_results, list) else []

        # Merge with deduplication (prefer STM > MTM > LTM)
        seen_content: set[str] = set()
        merged: list[MemoryItem] = []

        for tier_results in [stm_results, mtm_results, ltm_results]:
            for item in tier_results:
                content_key = item.content[:100].strip().lower()
                if content_key not in seen_content:
                    seen_content.add(content_key)
                    merged.append(item)

        return merged[:top_k]

    # ──────────────────────────────────────────────────────────
    # Context building
    # ──────────────────────────────────────────────────────────

    async def summarize_context(self, max_tokens: int = 4_000) -> str:
        """Build a summarized context string for agent prompt injection.

        Combines:
        - Recent STM context (within max_tokens/2)
        - Important MTM memories (top 5, importance >= 0.5)

        This is the main hook for token savings (AC-4.20).
        """
        stm_context = ""
        if hasattr(self.stm, "get_context_window"):
            stm_context = await self.stm.get_context_window(max_tokens // 2)

        mtm_items = await self._safe_search(
            self.mtm,
            MemoryQuery(text="", top_k=5, min_importance=0.5),
        )

        mtm_context = "\n".join(
            f"[{item.timestamp.strftime('%H:%M')}] {item.content[:200]}"
            for item in mtm_items
        )

        return (
            f"=== Recent Context ===\n{stm_context}\n\n"
            f"=== Key Memories ===\n{mtm_context}"
        )

    # ──────────────────────────────────────────────────────────
    # Memory lifecycle
    # ──────────────────────────────────────────────────────────

    async def forget(self, item_id: str) -> bool:
        """Delete a memory from all tiers."""
        stm_ok = await self._safe_delete(self.stm, item_id)
        mtm_ok = await self._safe_delete(self.mtm, item_id)
        ltm_ok = await self._safe_delete(self.ltm, item_id)
        return stm_ok or mtm_ok or ltm_ok

    async def clear_session(self, session_id: str):
        """Clear all memories for a session across all tiers."""
        await asyncio.gather(
            self._safe_clear(self.stm, session_id=session_id),
            self._safe_clear(self.mtm, session_id=session_id),
            self._safe_clear(self.ltm, session_id=session_id),
        )

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory from one tier to another."""
        tier_map = {
            MemoryTier.STM: self.stm,
            MemoryTier.MTM: self.mtm,
            MemoryTier.LTM: self.ltm,
        }
        source = tier_map.get(from_tier)
        dest = tier_map.get(to_tier)
        if not source or not dest:
            return False

        item = await source.read(item_id)
        if not item:
            return False

        await dest.write(item)
        return True

    async def consolidate(self):
        """Run periodic maintenance across all tiers."""
        if hasattr(self.ltm, "consolidate"):
            removed = await self.ltm.consolidate()
            logger.info("Consolidation: removed %d items from LTM", removed)

    # ──────────────────────────────────────────────────────────
    # Low-level tier access (for direct manipulation)
    # ──────────────────────────────────────────────────────────

    async def write_tier(
        self, item: MemoryItem, tier: MemoryTier
    ) -> str:
        """Write directly to a specific tier."""
        tier_map = {
            MemoryTier.STM: self.stm,
            MemoryTier.MTM: self.mtm,
            MemoryTier.LTM: self.ltm,
        }
        store = tier_map.get(tier)
        if not store:
            raise ValueError(f"Unknown tier: {tier}")
        return await store.write(item)

    async def read_tier(
        self, item_id: str, tier: MemoryTier
    ) -> Optional[MemoryItem]:
        """Read directly from a specific tier."""
        tier_map = {
            MemoryTier.STM: self.stm,
            MemoryTier.MTM: self.mtm,
            MemoryTier.LTM: self.ltm,
        }
        store = tier_map.get(tier)
        if not store:
            raise ValueError(f"Unknown tier: {tier}")
        return await store.read(item_id)

    async def search_tier(
        self, query: MemoryQuery, tier: MemoryTier
    ) -> list[MemoryItem]:
        """Search directly in a specific tier."""
        tier_map = {
            MemoryTier.STM: self.stm,
            MemoryTier.MTM: self.mtm,
            MemoryTier.LTM: self.ltm,
        }
        store = tier_map.get(tier)
        if not store:
            raise ValueError(f"Unknown tier: {tier}")
        return await store.search(query)

    # ──────────────────────────────────────────────────────────
    # Internal safety wrappers
    # ──────────────────────────────────────────────────────────

    async def _safe_search(
        self, store: MemoryStore, query: MemoryQuery
    ) -> list[MemoryItem]:
        try:
            return await store.search(query)
        except Exception as e:
            logger.warning("Search failed on %s: %s", type(store).__name__, e)
            return []

    async def _safe_delete(
        self, store: MemoryStore, item_id: str
    ) -> bool:
        try:
            return await store.delete(item_id)
        except Exception as e:
            logger.warning("Delete failed on %s: %s", type(store).__name__, e)
            return False

    async def _safe_clear(
        self,
        store: MemoryStore,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        try:
            await store.clear(agent_id=agent_id, session_id=session_id)
        except Exception as e:
            logger.warning("Clear failed on %s: %s", type(store).__name__, e)

    # ──────────────────────────────────────────────────────────
    # Diagnostics
    #──────────────────────────────────────────────────────────

    async def stats(self) -> dict:
        """Return usage statistics for all tiers."""
        stm_size = self.stm.size if hasattr(self.stm, "size") else "?"
        ltm_size = self.ltm.size if hasattr(self.ltm, "size") else "?"

        mtm_size = "?"
        if hasattr(self.mtm, "count") and asyncio.iscoroutinefunction(self.mtm.count):
            mtm_size = await self.mtm.count()
        elif hasattr(self.mtm, "size"):
            mtm_size = self.mtm.size

        return {
            "stm_items": stm_size,
            "mtm_items": mtm_size,
            "ltm_items": ltm_size,
        }


# ================================================================
# Default factory functions
# ================================================================

def _create_default_stm() -> MemoryStore:
    """Create a default STMStore."""
    from model_harness.memory.stm import STMStore

    return STMStore(max_items=100, max_tokens=10_000)


def _create_default_mtm() -> MemoryStore:
    """Create a default MTMStore."""
    from model_harness.memory.mtm import MTMStore

    return MTMStore(db_path="memory/mtm.db")


def _create_default_ltm() -> MemoryStore:
    """Create a default LTMStore."""
    from model_harness.memory.ltm import LTMStore

    return LTMStore(storage_path="memory/ltm")
