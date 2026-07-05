"""
Canonical MemoryStore ABC (Phase 4).

Abstract interface for all memory storage backends (STM, MTM, LTM).
Every concrete store must implement these six methods.

The actual abstract class lives HERE.  The file ``store_base.py`` is a
backward-compatibility shim that re-exports from this module.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    All three tiers (STM, MTM, LTM) implement this interface so that
    the MemoryManager can interact with them uniformly.

    Methods:
        write:  Store a MemoryItem. Returns its ID.
        read:   Retrieve a single MemoryItem by ID.
        search: Search for items matching a MemoryQuery.
        update: Patch an existing item's fields.
        delete: Remove a single item by ID.
        clear:  Bulk-delete items by agent_id or session_id.
    """

    @abstractmethod
    async def write(self, item: MemoryItem) -> str:
        """Store a memory item. Returns the item ID."""
        ...

    @abstractmethod
    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID."""
        ...

    @abstractmethod
    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items matching the query."""
        ...

    @abstractmethod
    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or content of an existing memory item."""
        ...

    @abstractmethod
    async def delete(self, item_id: str) -> bool:
        """Remove a memory item."""
        ...

    @abstractmethod
    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching criteria."""
        ...


__all__ = ["MemoryStore"]
