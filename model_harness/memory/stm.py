"""
STM — Short-Term Memory Store (Phase 4).

In-memory ring buffer for the active conversation context.
Keeps the most recent N memories; oldest are evicted when buffer is full.
Token-budget-aware eviction ensures the context window stays within limits.

Acceptance Criteria:
  - AC-4.1:  Write 150 items to STM(max_items=100): oldest 50 evicted
  - AC-4.2:  Token budget eviction
  - AC-4.3:  get_context_window returns items within token budget
  - AC-4.4:  Empty query returns most recent items
  - AC-4.5:  Text search is case-insensitive with importance filter
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional
from model_harness.memory.store_base import MemoryStore

from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    MemoryStore,
    estimate_tokens,
)

logger = logging.getLogger(__name__)


class STMStore(MemoryStore):
    """Short-term memory: in-memory ring buffer.

    Thread-safety note: STM is intended for single-session use within
    a single asyncio event loop. For cross-thread access, use an
    asyncio.Lock externally.

    Args:
        max_items:  Maximum number of items before oldest are evicted.
        max_tokens: Token budget before oldest items are evicted.
    """

    def __init__(self, max_items: int = 100, max_tokens: int = 10_000):
        self.max_items = max_items
        self.max_tokens = max_tokens
        self._buffer: OrderedDict[str, MemoryItem] = OrderedDict()
        self._token_count = 0

    async def write(self, item: MemoryItem) -> str:
        """Store a memory item. Returns the item ID.

        Evicts oldest items if either max_items or max_tokens is exceeded.
        """
        item_tokens = estimate_tokens(item.content)

        # Evict oldest if over token budget
        while self._token_count + item_tokens > self.max_tokens and self._buffer:
            oldest_key, oldest_item = self._buffer.popitem(last=False)
            self._token_count -= estimate_tokens(oldest_item.content)

        # Evict oldest if over item count
        while len(self._buffer) >= self.max_items:
            oldest_key, oldest_item = self._buffer.popitem(last=False)
            self._token_count -= estimate_tokens(oldest_item.content)

        self._buffer[item.id] = item
        self._token_count += item_tokens
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        """Retrieve a specific memory item by ID."""
        item = self._buffer.get(item_id)
        if item is not None:
            item.access_count += 1
        return item

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search memory items. STM uses recency + text matching.

        - Empty text: returns most recent items (reverse chronological).
        - With text: returns items containing the text (case-insensitive).
        - Respects min_importance, agent_id, session_id, user_id filters.
        """
        results: list[MemoryItem] = []

        # Iterate in reverse chronological order (newest first)
        for item in reversed(self._buffer.values()):
            if len(results) >= query.top_k:
                break

            # Apply filters
            if query.min_importance > 0 and item.importance < query.min_importance:
                continue
            if query.agent_id and item.agent_id != query.agent_id:
                continue
            if query.session_id and item.session_id != query.session_id:
                continue
            if query.user_id and item.user_id != query.user_id:
                continue

            # Time range filters
            if query.start_time and item.timestamp < query.start_time:
                continue
            if query.end_time and item.timestamp > query.end_time:
                continue

            # Text search (case-insensitive substring)
            if query.text and query.text.lower() not in item.content.lower():
                continue

            item.access_count += 1
            results.append(item)

        return results

    async def update(self, item_id: str, updates: dict) -> bool:
        """Update metadata or fields of an existing memory item."""
        if item_id not in self._buffer:
            return False

        item = self._buffer[item_id]
        old_tokens = estimate_tokens(item.content)

        for key, value in updates.items():
            if hasattr(item, key) and key != "id":
                setattr(item, key, value)

        # Adjust token count if content changed
        new_tokens = estimate_tokens(item.content)
        self._token_count += (new_tokens - old_tokens)

        return True

    async def delete(self, item_id: str) -> bool:
        """Remove a memory item."""
        if item_id in self._buffer:
            old_item = self._buffer.pop(item_id)
            self._token_count -= estimate_tokens(old_item.content)
            return True
        return False

    async def clear(
        self,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Clear memories matching criteria.

        - With agent_id: clear only items for that agent.
        - With session_id: clear only items for that session.
        - With neither: clear everything.
        """
        if agent_id:
            to_remove = [
                k for k, v in self._buffer.items() if v.agent_id == agent_id
            ]
        elif session_id:
            to_remove = [
                k for k, v in self._buffer.items() if v.session_id == session_id
            ]
        else:
            to_remove = list(self._buffer.keys())

        for k in to_remove:
            old_item = self._buffer.pop(k, None)
            if old_item:
                self._token_count -= estimate_tokens(old_item.content)

    async def get_context_window(self, max_tokens: int = 4_000) -> str:
        """Build a context string from recent memories, token-aware.

        Returns the most recent items whose combined estimated tokens
        do not exceed max_tokens, joined with newlines, in chronological order.
        """
        items = list(self._buffer.values())
        context_parts: list[str] = []
        used_tokens = 0

        # Walk newest → oldest, collect, then reverse for chronological output
        for item in reversed(items):
            item_tokens = estimate_tokens(item.content)
            if used_tokens + item_tokens > max_tokens:
                break
            context_parts.insert(0, item.content)
            used_tokens += item_tokens

        return "\n".join(context_parts)

    @property
    def size(self) -> int:
        """Number of items currently in the buffer."""
        return len(self._buffer)

    @property
    def token_count(self) -> int:
        """Estimated token count of all items in buffer."""
        return self._token_count
