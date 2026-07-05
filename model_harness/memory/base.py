"""
Abstract base class for all memory storage backends (Phase 4).

Defines the MemoryStore ABC that STM, MTM, and LTM implementations must
conform to. This is the canonical location of the MemoryStore interface.

All stores implement the same six operations:
  - write:   Store a new memory item
  - read:    Retrieve a specific item by ID
  - search:  Query items by text/metadata/semantic similarity
  - update:  Modify an existing item
  - delete:  Remove a single item
  - clear:   Bulk removal by agent_id or session_id
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    All methods are async to support both in-memory and network-backed stores.
    """

    @abstractmethod
    async def write(self, item: MemoryItem) -> str:
        """Store a memory item.

        Args:
            item: The memory item to store.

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
            The memory item, or None if not found.
        """
        ...

    @abstractmethod
    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items matching the query.

        Args:
            query: Search parameters (text, filters, limits).

        Returns:
            List of matching memory items, ranked by relevance/recency.
        """
        ...

    @abstractmethod
    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or content of an existing memory item.

        Args:
            item_id: The ID of the item to update.
            updates: Dict of field → new_value pairs.

        Returns:
            True if the item was found and updated.
        """
        ...

    @abstractmethod
    async def delete(self, item_id: str) -> bool:
        """Remove a memory item.

        Args:
            item_id: The ID of the item to remove.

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

        If neither agent_id nor session_id is provided, clears ALL items.
        If agent_id is provided, clears only items for that agent.
        If session_id is provided (and no agent_id), clears only that session.

        Args:
            agent_id: If provided, clear only items for this agent.
            session_id: If provided, clear only items for this session.
        """
        ...


__all__ = ["MemoryStore"]
