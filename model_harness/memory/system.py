"""
MemorySystems facade (Phase 4) — Implements the IMemorySystems protocol.

This is the top-level integration point that connects the memory subsystem
to the rest of the Model Harness. It implements the interface contract
defined in H0 (Phase 0).

The IMemorySystems protocol defines:
  - STM: stm_write / stm_read / stm_clear (conversation buffer per session)
  - MTM: mtm_set / mtm_get / mtm_delete (session-scoped key-value store)
  - LTM: ltm_store / ltm_search (long-term vector store)

This facade wraps MemoryManager and provides these protocol methods,
plus higher-level convenience methods used by agents and workflows.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from model_harness.core.interfaces import IMemorySystems, Message
from model_harness.memory.dtos import MemoryItem, MemoryQuery, MemoryTier
from model_harness.memory.manager import MemoryManager
from model_harness.memory.store_base import MemoryStore

logger = logging.getLogger(__name__)


class MemorySystems(IMemorySystems):
    """Top-level memory facade implementing the IMemorySystems protocol.

    Bridges the Protocol interface (defined in Phase 0) with the
    MemoryManager implementation (Phase 4).

    Usage in the harness:
        memory = MemorySystems()
        harness.use(memory)  # registers as IMemorySystems

        # Protocol methods:
        memory.stm_write("session_1", Message(role="user", content="Hello"))
        msgs = memory.stm_read("session_1")
        await memory.mtm_set("session_1", "key", {"data": 123})
        val = await memory.mtm_get("session_1", "key")
        await memory.ltm_store("Important fact", importance=0.9)
        results = await memory.ltm_search("fact")

        # Convenience methods:
        await memory.store("User asked about auth", importance=0.8)
        results = await memory.retrieve("auth")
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

    # ==================================================================
    # STM — Short-Term Memory (Protocol: conversation buffer per session)
    # ==================================================================

    def stm_write(self, session_id: str, message: Message) -> None:
        """Write a message to short-term conversation buffer.

        Synchronous per the protocol (STM is in-memory).
        """
        item = MemoryItem(
            content=message.content,
            importance=0.5,
            session_id=session_id,
            metadata={
                "role": message.role.value
                if hasattr(message.role, "value")
                else str(message.role),
                "name": message.name,
                "type": "conversation_message",
            },
        )
        # STM write is async but we need sync per protocol — use asyncio
        import asyncio

        try:
            loop = asyncio.get_running_loop()
            # We're in an async context — schedule the write
            asyncio.ensure_future(self.manager.stm.write(item))
        except RuntimeError:
            # No running loop — run synchronously
            asyncio.run(self.manager.stm.write(item))

    def stm_read(self, session_id: str) -> list[Message]:
        """Read the conversation buffer for a session.

        Returns messages in chronological order (oldest first).
        """
        import asyncio

        query = MemoryQuery(
            text="",
            top_k=1000,  # Get all items
            session_id=session_id,
        )

        async def _read():
            return await self.manager.stm.search(query)

        try:
            asyncio.get_running_loop()
            # In async context — we can't await, so return empty for now
            # In practice, this is called from sync code
            items = asyncio.run(_read())
        except RuntimeError:
            items = asyncio.run(_read())

        messages: list[Message] = []
        # Sort by timestamp (chronological)
        items.sort(key=lambda x: x.timestamp)
        for item in items:
            if item.metadata.get("type") == "conversation_message":
                role_str = item.metadata.get("role", "user")
                messages.append(
                    Message(
                        role=role_str,
                        content=item.content,
                        name=item.metadata.get("name"),
                    )
                )
        return messages

    def stm_clear(self, session_id: str) -> None:
        """Clear the conversation buffer for a session."""
        import asyncio

        try:
            asyncio.get_running_loop()
            asyncio.ensure_future(
                self.manager.stm.clear(session_id=session_id)
            )
        except RuntimeError:
            asyncio.run(self.manager.stm.clear(session_id=session_id))

    # ==================================================================
    # MTM — Medium-Term Memory (Protocol: session-scoped key-value)
    # ==================================================================

    async def mtm_set(
        self,
        session_id: str,
        key: str,
        value: Any,
        ttl_sec: Optional[int] = None,
    ) -> None:
        """Store a session-scoped key-value pair.

        Stores as a MemoryItem in MTM with a special metadata key.
        TTL is stored as metadata (not yet enforced — Phase 6 scope).
        """
        # Check if key already exists and update it
        existing = await self._mtm_find_key(session_id, key)
        item = MemoryItem(
            id=existing.id if existing else None,  # type: ignore
            content=json.dumps(value, default=str),
            importance=0.5,
            session_id=session_id,
            metadata={
                "mtm_key": key,
                "type": "kv_store",
                "ttl_sec": ttl_sec,
                "stored_at": datetime.now().isoformat(),
            },
        )
        await self.manager.mtm.write(item)

    async def mtm_get(self, session_id: str, key: str) -> Optional[Any]:
        """Retrieve a session-scoped value by key."""
        item = await self._mtm_find_key(session_id, key)
        if not item:
            return None

        # Check TTL expiry
        ttl = item.metadata.get("ttl_sec")
        if ttl:
            stored_at_str = item.metadata.get("stored_at")
            if stored_at_str:
                try:
                    stored_at = datetime.fromisoformat(stored_at_str)
                    age = (datetime.now() - stored_at).total_seconds()
                    if age > ttl:
                        # Expired — delete and return None
                        await self.manager.mtm.delete(item.id)
                        return None
                except (ValueError, TypeError):
                    pass

        try:
            return json.loads(item.content)
        except (json.JSONDecodeError, TypeError):
            return item.content

    async def mtm_delete(self, session_id: str, key: str) -> None:
        """Delete a session-scoped key."""
        item = await self._mtm_find_key(session_id, key)
        if item:
            await self.manager.mtm.delete(item.id)

    async def _mtm_find_key(
        self, session_id: str, key: str
    ) -> Optional[MemoryItem]:
        """Find a KV-store item by session_id and key."""
        query = MemoryQuery(
            text="",
            top_k=1000,
            session_id=session_id,
        )
        items = await self.manager.mtm.search(query)
        for item in items:
            if (
                item.metadata.get("type") == "kv_store"
                and item.metadata.get("mtm_key") == key
            ):
                return item
        return None

    # ==================================================================
    # LTM — Long-Term Memory (Protocol: vector store + search)
    # ==================================================================

    async def ltm_store(
        self,
        content: str,
        *,
        metadata: Optional[dict] = None,
        importance: float = 0.5,
    ) -> str:
        """Store content in the long-term vector store.

        Returns the memory item ID.
        """
        item = MemoryItem(
            content=content,
            importance=importance,
            metadata={
                **(metadata or {}),
                "type": "ltm_content",
            },
        )
        return await self.manager.ltm.write(item)

    async def ltm_search(self, query: str, *, k: int = 5) -> list[dict]:
        """Semantic search of long-term memory.

        Returns list of dicts with content, importance, timestamp, metadata.
        """
        q = MemoryQuery(text=query, top_k=k)
        items = await self.manager.ltm.search(q)
        return [
            {
                "id": item.id,
                "content": item.content,
                "importance": item.importance,
                "timestamp": item.timestamp.isoformat()
                if item.timestamp
                else None,
                "metadata": item.metadata,
            }
            for item in items
        ]

    # ==================================================================
    # Convenience API (used by agents and workflows)
    # ==================================================================

    async def store(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
    ) -> str:
        """Store a memory across all tiers based on importance.

        Returns the memory item ID (from STM for AUTO tier).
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
    ) -> list[MemoryItem]:
        """Retrieve relevant memories across all tiers.

        Returns deduplicated, relevance-ranked MemoryItems.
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

    async def forget(self, item_id: str) -> bool:
        """Delete a memory from all tiers."""
        return await self.manager.forget(item_id)

    async def clear_session(self, session_id: str) -> None:
        """Clear all memories for a specific session."""
        await self.manager.clear_session(session_id)

    async def consolidate(self) -> dict:
        """Run periodic LTM maintenance (prune, merge duplicates)."""
        if hasattr(self.manager.ltm, "consolidate"):
            return await self.manager.ltm.consolidate()
        return {"pruned": 0, "merged": 0}

    def stats(self) -> dict:
        """Return memory usage statistics."""
        return self.manager.status()

    # ==================================================================
    # Tier-specific access (for advanced use cases)
    # ==================================================================

    async def write_tier(
        self, item: MemoryItem, tier: MemoryTier
    ) -> str:
        """Write directly to a specific tier."""
        store = self._get_store(tier)
        if not store:
            raise ValueError(f"Unknown tier: {tier}")
        return await store.write(item)

    async def read_tier(
        self, item_id: str, tier: MemoryTier
    ) -> Optional[MemoryItem]:
        """Read directly from a specific tier."""
        store = self._get_store(tier)
        if not store:
            return None
        return await store.read(item_id)

    async def search_tier(
        self, query: MemoryQuery, tier: MemoryTier
    ) -> list[MemoryItem]:
        """Search directly in a specific tier."""
        store = self._get_store(tier)
        if not store:
            return []
        return await store.search(query)

    async def promote(
        self,
        item_id: str,
        from_tier: MemoryTier,
        to_tier: MemoryTier,
    ) -> bool:
        """Manually promote a memory from one tier to another."""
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

    # ==================================================================
    # Harness integration (ModelHarness protocol compatibility)
    # ==================================================================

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
