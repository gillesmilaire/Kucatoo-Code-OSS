"""
Canonical MemoryStore ABC (Phase 4).

Abstract interface for all three memory storage backends (STM, MTM, LTM).
Every concrete store (STMStore, MTMStore, LTMStore) must implement this.

NOTE: ``base.py`` and ``store_base.py`` are both importable.
Canonical source of the ABC is THIS file (``store_base.py``).
``base.py`` is a backwards-compat shim that re-exports from here.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    All three tiers (STM, MTM, LTM) implement this interface.
    The MemoryManager orchestrates them transparently.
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
        """Remove a memory item. Returns True if item existed."""
        ...

    @abstractmethod
    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching criteria.

        If both agent_id and session_id are None, clears ALL memories.
        """
        ...


__all__ = ["MemoryStore"]
