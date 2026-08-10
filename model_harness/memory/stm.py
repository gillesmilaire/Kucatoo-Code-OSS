"""
Short-Term Memory (STM) - In-memory ring buffer (Phase 4).

Keeps the most recent N memories. Oldest items are evicted when the buffer
is full (by item count or token budget). Used for active conversation
context within a single agent run.

Design:
  - OrderedDict for O(1) append + eviction
  - Case-insensitive text search (AC-4.5)
  - get_context_window() for building prompt context (AC-4.3)
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Optional

from model_harness.memory.store_base import MemoryStore
from model_harness.memory.dtos import (
    ADMISSION_COMMITTED,
    MemoryItem,
    MemoryQuery,
    estimate_tokens,
)

logger = logging.getLogger(__name__)


class STMStore(MemoryStore):
    """Short-term memory: in-memory ring buffer.

    Args:
        max_items: Maximum number of items to keep.
        max_tokens: Maximum total tokens to keep (estimated).
    """

    def __init__(
        self,
        max_items: int = 100,
        max_tokens: int = 10_000,
    ):
        self.max_items = max_items
        self.max_tokens = max_tokens
        self._buffer: OrderedDict[str, MemoryItem] = OrderedDict()
        self._token_count: int = 0

    # ------------------------------------------------------------------ #
    # Core interface
    # ------------------------------------------------------------------ #

    async def write(self, item: MemoryItem) -> str:
        """Store a memory item, evicting oldest if necessary.

        Eviction rules:
          1. If adding this item exceeds token budget, evict oldest
             until there's room (AC-4.2).
          2. If item count exceeds max_items, evict oldest (AC-4.1).
        """
        item_tokens = estimate_tokens(item.content)

        # Evict oldest to make token room
        while (
            self._token_count + item_tokens > self.max_tokens
            and self._buffer
        ):
            self._evict_oldest()

        # Evict oldest to make item-count room
        while len(self._buffer) >= self.max_items:
            self._evict_oldest()

        self._buffer[item.id] = item
        self._token_count += item_tokens
        return item.id

    async def read(self, item_id: str) -> Optional[MemoryItem]:
        return self._buffer.get(item_id)

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        """Search STM by recency + text match.

        - Empty text query: returns most recent items (AC-4.4)
        - With text: returns items containing the text (AC-4.5)
        - min_importance filter respected
        - candidate memories excluded unless ``query.include_candidates``
          (verification-gated admission; admin views opt in)
        """
        results: list[MemoryItem] = []
        include_candidates = getattr(query, "include_candidates", False)
        # Iterate in reverse insertion order (most recent first)
        for item in reversed(self._buffer.values()):
            if len(results) >= query.top_k:
                break

            # Admission gating: candidates are not retrievable by default
            if not include_candidates and item.admission != ADMISSION_COMMITTED:
                continue

            # Importance filter
            if query.min_importance > 0 and item.importance < query.min_importance:
                continue

            # Agent / session / user filters
            if query.agent_id and item.agent_id != query.agent_id:
                continue
            if query.session_id and item.session_id != query.session_id:
                continue
            if query.user_id and item.user_id != query.user_id:
                continue

            # Text search (case-insensitive substring)
            if query.text:
                if query.text.lower() not in item.content.lower():
                    continue

            # Time range filter
            if query.start_time and item.timestamp < query.start_time:
                continue
            if query.end_time and item.timestamp > query.end_time:
                continue

            results.append(item)
        return results

    async def update(self, item_id: str, updates: dict) -> bool:
        if item_id not in self._buffer:
            return False
        item = self._buffer[item_id]

        # Handle content change - need to adjust token count
        if "content" in updates:
            old_tokens = estimate_tokens(item.content)
            new_tokens = estimate_tokens(updates["content"])
            self._token_count += new_tokens - old_tokens

        for key, value in updates.items():
            if hasattr(item, key):
                setattr(item, key, value)
        return True

    async def delete(self, item_id: str) -> bool:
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
            old_item = self._buffer.pop(k)
            self._token_count -= estimate_tokens(old_item.content)

    # ------------------------------------------------------------------ #
    # STM-specific helpers
    # ------------------------------------------------------------------ #

    async def get_context_window(self, max_tokens: int = 4000) -> str:
        """Build a context string from recent memories, token-aware.

        Returns the most recent items whose combined estimated tokens
        do not exceed max_tokens, joined by newlines in chronological
        order (oldest -> newest). (AC-4.3)
        """
        items = list(self._buffer.values())
        context_parts: list[str] = []
        used_tokens = 0

        # Walk from most recent backward; candidates are never injected
        # into prompt context (verification-gated admission).
        for item in reversed(items):
            if item.admission != ADMISSION_COMMITTED:
                continue
            item_tokens = estimate_tokens(item.content)
            if used_tokens + item_tokens > max_tokens:
                break
            context_parts.insert(0, item.content)
            used_tokens += item_tokens

        return "\n".join(context_parts)

    @property
    def size(self) -> int:
        """Current number of items in the buffer."""
        return len(self._buffer)

    async def list_candidates(self) -> list[MemoryItem]:
        """Return all uncommitted (candidate) memories, most recent first.

        Admin-only view: candidates are invisible to normal search/recall
        until committed.
        """
        return [
            item
            for item in reversed(self._buffer.values())
            if item.admission != ADMISSION_COMMITTED
        ]

    @property
    def token_count(self) -> int:
        """Current estimated token count."""
        return self._token_count

    def _evict_oldest(self) -> None:
        """Remove the oldest item from the buffer."""
        if not self._buffer:
            return
        _key, oldest = self._buffer.popitem(last=False)
        self._token_count -= estimate_tokens(oldest.content)
        logger.debug(
            "STM evicted item %s (%d tokens)",
            oldest.id,
            estimate_tokens(oldest.content),
        )
