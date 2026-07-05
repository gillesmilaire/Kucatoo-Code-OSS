"""
Abstract base class for memory storage backends (Phase 4).

All three tiers (STM, MTM, LTM) implement this interface, enabling
polymorphic usage via the MemoryManager orchestrator.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    Every tier implements these six operations:
      - write:    Store a memory item
      - read:     Retrieve a specific item by ID
      - search:   Query memories matching criteria
      - update:   Modify an existing item
      - delete:   Remove a specific item
      - clear:    Bulk-remove items matching scope criteria
    """

    @abstractmethod
    async def write(self, item: MemoryItem) -> str:
        """Store a memory item.

        Args:
            item: The MemoryItem to store.

        Returns:
            The item's ID (same as item.id).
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
        """Search for memory items matching the query.

        Args:
            query: Search parameters (text, filters, top_k).

        Returns:
            A list of matching MemoryItems, sorted by relevance/recency.
        """
        ...

    @abstractmethod
    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or content of an existing memory item.

        Args:
            item_id: The ID of the item to update.
            updates: Dict of field→value pairs to set.

        Returns:
            True if the item was found and updated, False otherwise.
        """
        ...

    @abstractmethod
    async def delete(self, item_id: str) -> bool:
        """Remove a single memory item.

        Args:
            item_id: The ID of the item to remove.

        Returns:
            True if the item was found and deleted, False otherwise.
        """
        ...

    @abstractmethod
    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching scope criteria.

        If neither agent_id nor session_id is provided, clears ALL memories.

        Args:
            agent_id: If provided, clear only memories for this agent.
            session_id: If provided, clear only memories for this session.
        """
        ...
