"""
Backwards-compatibility shim — re-exports from embeddings.py.

Canonical embedding provider is in embeddings.py.
This file exists so existing imports `from model_harness.memory.embedding import ...`
continue to work.
"""

from model_harness.memory.embeddings import (  # noqa: F401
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
