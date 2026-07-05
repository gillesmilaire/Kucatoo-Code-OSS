"""
MemoryStore Abstract Base Class (Phase 4).

Shared interface for STM, MTM, and LTM backends.
Extracted into its own module to avoid circular imports between
the dtos and store implementations.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from model_harness.memory.dtos import MemoryItem, MemoryQuery


class MemoryStore(ABC):
    """Abstract interface for a memory storage backend.

    All three tiers (STM, MTM, LTM) implement this interface.
    The MemoryManager orchestrator treats them interchangeably.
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
