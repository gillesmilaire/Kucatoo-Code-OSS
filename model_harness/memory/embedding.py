"""
Compatibility shim — re-exports from embeddings.py.

The canonical EmbeddingProvider lives in embeddings.py.
This module exists for backwards compatibility.
"""

from model_harness.memory.embeddings import (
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
