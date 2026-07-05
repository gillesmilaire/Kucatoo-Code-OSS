"""
Backward-compatibility shim: re-exports everything from ``embeddings.py``.

Both ``embedding`` (singular) and ``embeddings`` (plural) are used
across the codebase.  This module ensures all import paths resolve
to the same canonical implementation.

Canonical source: model_harness.memory.embeddings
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
