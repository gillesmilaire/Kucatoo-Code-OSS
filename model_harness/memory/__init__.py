"""
Memory Systems (Phase 4) — Public API exports.

Importable as: from model_harness.memory import MemoryManager, STMStore, ...

Three-tier memory system modeled on human cognition:
  - STM (Short-Term Memory): In-memory ring buffer for active conversation
  - MTM (Medium-Term Memory): SQLite + embeddings for session-scoped recall
  - LTM (Long-Term Memory): Vector store + summarization for permanent memory
"""

from model_harness.memory.base import MemoryStore
from model_harness.memory.dtos import (
    MemoryItem,
    MemoryQuery,
    MemoryTier,
    cosine_similarity,
    estimate_tokens,
)
from model_harness.memory.embeddings import (
    EmbeddingEngine,
    EmbeddingProvider,
    FallbackEmbeddingEngine,
    LocalEmbeddingEngine,
    RemoteEmbeddingEngine,
)
from model_harness.memory.ltm import LTMStore
from model_harness.memory.manager import MemoryManager
from model_harness.memory.mtm import MTMStore
from model_harness.memory.stm import STMStore

__all__ = [
    # Base ABC
    "MemoryStore",
    # DTOs
    "MemoryItem",
    "MemoryQuery",
    "MemoryTier",
    "cosine_similarity",
    "estimate_tokens",
    # Stores
    "STMStore",
    "MTMStore",
    "LTMStore",
    # Manager
    "MemoryManager",
    # Embeddings
    "EmbeddingProvider",
    "EmbeddingEngine",
    "LocalEmbeddingEngine",
    "RemoteEmbeddingEngine",
    "FallbackEmbeddingEngine",
]
