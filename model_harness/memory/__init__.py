"""
Phase 4: Memory Systems (H4)

Three-tier memory architecture for the Model Harness:
  - STM (Short-Term Memory): In-memory ring buffer for active conversation
  - MTM (Medium-Term Memory): SQLite + embeddings for session persistence
  - LTM (Long-Term Memory): Vector storage + summarization for cross-session

Public API:
    from model_harness.memory import (
        MemoryManager,
        MemorySystems,
        MemoryItem,
        MemoryQuery,
        MemoryTier,
        STMStore,
        MTMStore,
        LTMStore,
        EmbeddingProvider,
    )

    memory = MemorySystems()
    await memory.store("Hello world", importance=0.8)
    results = await memory.retrieve("hello")
"""

# Canonical imports — embedding/embeddings and base/store_base are
# kept as shims for backward compatibility, but we import from the
# canonical modules here.

from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    MemoryTier,
    cosine_similarity,
    estimate_tokens,
)
from model_harness.memory.embeddings import (
    EmbeddingProvider,
    FallbackEmbeddingEngine,
    LocalEmbeddingEngine,
    RemoteEmbeddingEngine,
)
from model_harness.memory.base import MemoryStore
from model_harness.memory.stm import STMStore
from model_harness.memory.mtm import MTMStore
from model_harness.memory.ltm import LTMStore
from model_harness.memory.manager import MemoryManager
from model_harness.memory.system import MemorySystems
from model_harness.memory.memory_agent import MemoryAwareAgent

__all__ = [
    "MemoryManager",
    "MemorySystems",
    "MemoryStore",
    "MemoryItem",
    "MemoryQuery",
    "MemoryTier",
    "STMStore",
    "MTMStore",
    "LTMStore",
    "EmbeddingProvider",
    "FallbackEmbeddingEngine",
    "LocalEmbeddingEngine",
    "RemoteEmbeddingEngine",
    "MemoryAwareAgent",
    "cosine_similarity",
    "estimate_tokens",
]
