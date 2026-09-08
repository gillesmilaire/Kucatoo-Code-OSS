"""
MemorySystems facade (Phase 4) - Implements the IMemorySystems protocol.

This is the top-level integration point that connects the memory subsystem
to the rest of the Model Harness. It implements the interface contract
defined in H0 (Phase 0).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.memory.dtos import (
    ADMISSION_COMMITTED,
    MemoryItem,
    MemoryQuery,
    MemoryTier,
)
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

    # ------------------------------------------------------------------ #
    # Module metadata (harness registration)
    # ------------------------------------------------------------------ #

    @property
    def module_name(self) -> str:
        """Module name for harness registration."""
        return "memory_systems"

    # ------------------------------------------------------------------ #
    # Primary API (used by agents and workflows)
    # ------------------------------------------------------------------ #

    async def store(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
        admission: str = ADMISSION_COMMITTED,
    ) -> str:
        """Store a memory item.

        ``admission`` implements verification-gated admission:
        "committed" (default) is immediately retrievable; "candidate" is
        stored but invisible to retrieve()/context injection until
        ``commit()`` is called.

        Call-site policy: the agent-run episode writer
        (``BaseAgent._finalize_run_memory`` in model_harness/agents/base.py)
        passes "committed" when the run produced tool evidence (at least
        one successful tool observation) and "candidate" for pure-prose
        runs. The safe default here stays committed; candidates are only
        created when a caller explicitly requests it.

        Returns the memory item ID.
        """
        return await self.manager.remember(
            content=content,
            importance=importance,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata,
            admission=admission,
        )

    async def retrieve(
        self,
        query: str = "",
        top_k: int = 5,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        min_importance: float = 0.0,
        include_candidates: bool = False,
    ) -> list[MemoryItem]:
        """Retrieve relevant memories across all tiers.

        Returns deduplicated, relevance-ranked results. Candidate
        (uncommitted) memories are excluded unless ``include_candidates``
        is True (admin views only — never for prompt injection).
        """
        return await self.manager.recall(
            query=query,
            top_k=top_k,
            agent_id=agent_id,
            session_id=session_id,
            user_id=user_id,
            min_importance=min_importance,
            include_candidates=include_candidates,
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

    # ------------------------------------------------------------------ #
    # Lifecycle operations
    # ------------------------------------------------------------------ #

    async def forget(self, item_id: str) -> bool:
        """Delete a memory item from all tiers."""
        return await self.manager.forget(item_id)

    async def commit(self, item_id: str) -> bool:
        """Promote a candidate memory to committed (verification gate).

        Returns True if the item was found in at least one tier.
        """
        return await self.manager.commit(item_id)

    async def list_candidates(self) -> list[MemoryItem]:
        """List all uncommitted (candidate) memories across tiers."""
        return await self.manager.list_candidates()

    async def clear_session(self, session_id: str):
        """Clear all memories for a specific session."""
        await self.manager.clear_session(session_id)

    async def consolidate(self):
        """Run periodic maintenance (prune low-importance, consolidate LTM)."""
        return await self.manager.consolidate()

    # ------------------------------------------------------------------ #
    # Advanced operations
    # ------------------------------------------------------------------ #

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory from one tier to another."""
        return await self.manager.promote(item_id, from_tier, to_tier)

    async def write_tier(
        self, item: MemoryItem, tier: MemoryTier
    ) -> str:
        """Write directly to a specific tier."""
        return await self.manager.write_tier(item, tier)

    async def read_tier(
        self, item_id: str, tier: MemoryTier
    ) -> Optional[MemoryItem]:
        """Read directly from a specific tier."""
        return await self.manager.read_tier(item_id, tier)

    async def search_tier(
        self, query: MemoryQuery, tier: MemoryTier
    ) -> list[MemoryItem]:
        """Search directly in a specific tier."""
        return await self.manager.search_tier(query, tier)

    async def stats(self) -> dict:
        """Return a summary of memory system status."""
        return await self.manager.stats()

    # ------------------------------------------------------------------ #
    # Harness integration (ModelHarness protocol compatibility)
    # ------------------------------------------------------------------ #

    async def initialize(self) -> None:
        """Initialize the memory system (called by harness on startup)."""
        stats = await self.manager.stats()
        logger.info(
            "MemorySystems initialized: STM=%s, MTM=%s, LTM=%s",
            stats.get("stm_items", "?"),
            stats.get("mtm_items", "?"),
            stats.get("ltm_items", "?"),
        )

    async def shutdown(self) -> None:
        """Cleanup (called by harness on shutdown)."""
        logger.info("MemorySystems shutdown")
