"""
Abstract base class for all memory storage backends (Phase 4).

Defines the MemoryStore ABC that STM, MTM, and LTM stores must implement.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    All three tiers (STM, MTM, LTM) implement this interface so they can
    be used interchangeably by the MemoryManager.
    """

    @abstractmethod
    async def write(self, item: MemoryItem) -> str:
        """Store a memory item.

        Args:
            item: The MemoryItem to store.

        Returns:
            The item ID.
        """
        ...

    @abstractmethod
    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID.

        Args:
            item_id: The unique identifier of the memory.

        Returns:
            The MemoryItem, or None if not found.
        """
        ...

    @abstractmethod
    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items matching the query.

        Args:
            query: The search parameters.

        Returns:
            A list of matching MemoryItems, ranked by relevance.
        """
        ...

    @abstractmethod
    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or content of an existing memory item.

        Args:
            item_id: The item to update.
            updates: Dict of field -> new_value.

        Returns:
            True if the item was found and updated.
        """
        ...

    @abstractmethod
    async def delete(self, item_id: str) -> bool:
        """Remove a memory item.

        Args:
            item_id: The item to delete.

        Returns:
            True if the item was found and deleted.
        """
        ...

    @abstractmethod
    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching criteria.

        Args:
            agent_id: If provided, only clear memories for this agent.
            session_id: If provided, only clear memories for this session.
                       If neither is provided, clear ALL memories.
        """
        ...

    # ------------------------------------------------------------------ #
    # Optional introspection / context APIs (P6 fix)
    #
    # MemoryManager consumes these (stats(), summarize_context()), but
    # not every backend can provide them. They are declared here with
    # safe, non-abstract defaults so stores that lack the capability
    # degrade gracefully (-1 / "") instead of raising AttributeError.
    # Backends that support them override with a property / coroutine
    # of the same signature (STM, MTM, LTM already do).
    # ------------------------------------------------------------------ #

    @property
    def size(self) -> int:
        """Number of items currently held, or -1 if the store can't tell."""
        return -1

    @property
    def token_count(self) -> int:
        """Estimated tokens currently held, or -1 if the store can't tell."""
        return -1

    @property
    def count(self) -> int:
        """Total number of stored memories, or -1 if the store can't tell."""
        return -1

    async def get_context_window(self, max_tokens: int = 4000) -> str:
        """Build a context string of recent memories within a token budget.

        Args:
            max_tokens: Token budget for the context window.

        Returns:
            Formatted context string; empty string when the store has no
            notion of a recency-ordered context window.
        """
        return ""


__all__ = ["MemoryStore"]
