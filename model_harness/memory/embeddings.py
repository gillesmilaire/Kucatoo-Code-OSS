"""
Embeddings module (Phase 4).

This is the canonical import path for the EmbeddingProvider and engines.
Re-exports from embedding.py for backward compatibility.
"""

from model_harness.memory.embedding import (
    EmbeddingEngine,
    EmbeddingProvider,
    FallbackEmbeddingEngine,
    LocalEmbeddingEngine,
    RemoteEmbeddingEngine,
)

__all__ = [
    "EmbeddingEngine",
    "EmbeddingProvider",
    "FallbackEmbeddingEngine",
    "LocalEmbeddingEngine",
    "RemoteEmbeddingEngine",
]
