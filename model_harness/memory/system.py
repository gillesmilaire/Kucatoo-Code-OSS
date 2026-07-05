"""
MemorySystems facade (Phase 4) — Implements the IMemorySystems protocol.

This is the top-level integration point that connects the memory subsystem
to the rest of the Model Harness. It implements the interface contract
defined in H0 (Phase 0).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery, MemoryTier
from model_harness.memory.manager import MemoryManager

logger = logging.getLogger(__name__)


class MemorySystems:
    """Top-level memory facade implementing the IMemorySystems protocol.

    This wraps MemoryManager and provides a clean integration surface for:
    - The Agent Framework (H3) to inject memory into reasoning loops
    - The Workflow Scheduler (H5) to persist workflow state
    - User Profiles (H8) to remember user preferences

    Usage in the harness:
        memory = MemorySystems()
        harness.use(memory)  # registers as IMemorySystems

        # From an agent:
        context = await memory.get_context(agent_id="react_agent_1")
        await memory.store("User asked about authentication", agent_id="react_agent_1")
    """

    def __init__(
        self,
        manager: Optional[MemoryManager] = None,
        stm: Any = None,
        mtm: Any = None,
        ltm: Any = None,
    ):
        """Initialize with either an existing MemoryManager or individual stores.

        Args:
            manager: Pre-built MemoryManager (takes priority).
            stm:     Custom STM store (used if manager is None).
            mtm:     Custom MTM store (used if manager is None).
            ltm:     Custom LTM store (used if manager is None).
        """
        if manager is not None:
            self.manager = manager
        else:
            self.manager = MemoryManager(stm=stm, mtm=mtm, ltm=ltm)

    # ──────────────────────────────────────────────────────────────
    # Primary API (used by agents and workflows)
    # ──────────────────────────────────────────────────────────────

    async def store(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
    ) -> str:
        """Store a memory item.

        Returns the memory item ID.
        """
        return await self.manager.remember(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata,
        )

    async def retrieve(
        self,
        query: str = "",
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        min_importance: float = 0.0,
    ) -> list[MemoryItem]:
        """Retrieve relevant memories across all tiers.

        Returns deduplicated, relevance-ranked results.
        """
        return await self.manager.recall(
            query=query,
            top_k=top_k,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
        )

    async def get_context(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        max_tokens: int = 4_000,
    ) -> str:
        """Build a context string from memory for agent prompt injection.

        This is the main token-savings mechanism: instead of passing the
        entire conversation history, we summarize the most relevant context.
        """
        return await self.manager.summarize_context(max_tokens=max_tokens)

    # ──────────────────────────────────────────────────────────────
    # Lifecycle operations
    # ──────────────────────────────────────────────────────────────

    async def forget(self, item_id: str) -> bool:
        """Delete a memory item from all tiers."""
        return await self.manager.forget(item_id)

    async def clear_session(self, session_id: str):
        """Clear all memories for a specific session."""
        await self.manager.clear_session(session_id)

    async def consolidate(self):
        """Run periodic maintenance (prune low-importance, consolidate LTM)."""
        # LTM consolidation
        if hasattr(self.manager.ltm, "consolidate"):
            await self.manager.ltm.consolidate()

    # ──────────────────────────────────────────────────────────────
    # Advanced operations (tier-specific access)
    # ──────────────────────────────────────────────────────────────

    async def write_tier(
        self, item: MemoryItem, tier: MemoryTier
    ) -> str:
        """Write directly to a specific tier."""
        if tier == MemoryTier.STM:
            return await self.manager.stm.write(item)
        elif tier == MemoryTier.MTM:
            return await self.manager.mtm.write(item)
        elif tier == MemoryTier.LTM:
            return await self.manager.ltm.write(item)
        raise ValueError(f"Unknown tier: {tier}")

    async def read_tier(
        self, item_id: str, tier: MemoryTier
    ) -> Optional[MemoryItem]:
        """Read directly from a specific tier."""
        if tier == MemoryTier.STM:
            return await self.manager.stm.read(item_id)
        elif tier == MemoryTier.MTM:
            return await self.manager.mtm.read(item_id)
        elif tier == MemoryTier.LTM:
            return await self.manager.ltm.read(item_id)
        return None

    async def search_tier(
        self, query: MemoryQuery, tier: MemoryTier
    ) -> list[MemoryItem]:
        """Search directly in a specific tier."""
        if tier == MemoryTier.STM:
            return await self.manager.stm.search(query)
        elif tier == MemoryTier.MTM:
            return await self.manager.mtm.search(query)
        elif tier == MemoryTier.LTM:
            return await self.manager.ltm.search(query)
        return []

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory from one tier to another.

        Reads from the source tier and writes to the destination.
        Does not delete from the source.
        """
        source = self._get_store(from_tier)
        dest = self._get_store(to_tier)
        if not source or not dest:
            return False

        item = await source.read(item_id)
        if not item:
            return False
        await dest.write(item)
        return True

    def _get_store(self, tier: MemoryTier) -> Optional[MemoryStore]:
        """Helper: get the store for a tier."""
        if tier == MemoryTier.STM:
            return self.manager.stm
        elif tier == MemoryTier.MTM:
            return self.manager.mtm
        elif tier == MemoryTier.LTM:
            return self.manager.ltm
        return None

    def stats(self) -> dict:
        """Return memory usage statistics."""
        return self.manager.status()

    # ──────────────────────────────────────────────────────────────
    # Harness integration (ModelHarness protocol compatibility)
    # ──────────────────────────────────────────────────────────────

    @property
    def name(self) -> str:
        """Module name for harness registration."""
        return "memory_systems"

    async def initialize(self) -> None:
        """Initialize the memory subsystem (called by harness on startup)."""
        stats = self.stats()
        logger.info(
            "MemorySystems initialized: STM=%s, MTM=%s, LTM=%s",
            stats.get("stm", {}).get("size", "?"),
            stats.get("mtm", {}).get("count", "?"),
            stats.get("ltm", {}).get("count", "?"),
        )

    async def shutdown(self) -> None:
        """Cleanup (called by harness on shutdown)."""
        logger.info("MemorySystems shutdown")
