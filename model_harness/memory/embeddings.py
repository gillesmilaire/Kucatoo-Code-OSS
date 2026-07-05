"""
Embedding Provider (Phase 4) — Pluggable embedding with automatic fallback.

This is the canonical embedding module.  All code (including the
old ``embedding.py`` file and the ``embeddings.py`` name) imports from
here, ensuring a single source of truth regardless of which filename
is used in import statements.

Fallback chain (tried in order):
  1. Local:  sentence-transformers (all-MiniLM-L6-v2)  — if installed
  2. Remote: OpenAI-compatible embeddings API            — if API key present
  3. Hash:   Deterministic hash-based pseudo-embeddings  — always works

Design Decision (ADR-003):
  Embeddings via model API (not local). Fallback: sentence-transformers
  for offline use, then hash-based for zero-dependency operation.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from abc import ABC, abstractmethod
from typing import Optional

logger = logging.getLogger(__name__)


# ================================================================
# Abstract Engine
# ================================================================

class EmbeddingEngine(ABC):
    """Abstract interface for embedding backends."""

    @abstractmethod
    async def embed(self, text: str) -> list[float]:
        """Embed text into a fixed-dimensional vector."""
        ...

    @property
    @abstractmethod
    def dim(self) -> int:
        """Return the embedding dimensionality."""
        ...

    @property
    def name(self) -> str:
        """Human-readable name for logging."""
        return type(self).__name__


# ================================================================
# Local Embedding Engine (sentence-transformers)
# ================================================================

class LocalEmbeddingEngine(EmbeddingEngine):
    """Uses sentence-transformers for local embedding.

    Loaded lazily — only triggers model download on first use.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self._model_name = model_name
        self._model = None
        self._dim_value = 384  # default for all-MiniLM-L6-v2

    def _ensure_model(self):
        if self._model is not None:
            return
        try:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name)
            # Get actual dimension
            test_vec = self._model.encode("dimension check")
            self._dim_value = len(test_vec.tolist())
            logger.info(
                "LocalEmbeddingEngine loaded: %s (dim=%d)",
                self._model_name,
                self._dim_value,
            )
        except ImportError:
            raise ImportError(
                "sentence-transformers is not installed. "
                "Install with: pip install sentence-transformers"
            )
        except Exception as e:
            logger.warning("Failed to load local embedding model: %s", e)
            raise

    @property
    def dim(self) -> int:
        if self._model is None:
            return self._dim_value  # expected dim before model load
        return self._dim_value

    async def embed(self, text: str) -> list[float]:
        self._ensure_model()
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, self._model.encode, text)
        return result.tolist()


# ================================================================
# Remote Embedding Engine (OpenAI-compatible)
# ================================================================

class RemoteEmbeddingEngine(EmbeddingEngine):
    """Uses an OpenAI-compatible API for embedding.

    Works with any provider that supports /embeddings endpoint.
    """

    def __init__(
        self,
        model: str = "text-embedding-3-small",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self._model = model
        self._api_key = api_key or os.getenv("OPENAI_API_KEY")
        self._base_url = base_url
        self._client = None
        self._dim_value = 1536  # default for text-embedding-3-small

    def _ensure_client(self):
        if self._client is not None:
            return
        if not self._api_key:
            raise ValueError("No API key available for remote embedding")
        from openai import OpenAI

        kwargs = {"api_key": self._api_key}
        if self._base_url:
            kwargs["base_url"] = self._base_url
        self._client = OpenAI(**kwargs)

    @property
    def dim(self) -> int:
        return self._dim_value

    async def embed(self, text: str) -> list[float]:
        self._ensure_client()
        loop = asyncio.get_event_loop()

        def _call():
            response = self._client.embeddings.create(
                model=self._model,
                input=text,
            )
            return response.data[0].embedding

        result = await loop.run_in_executor(None, _call)
        self._dim_value = len(result)
        return result


# ================================================================
# Fallback Embedding Engine (hash-based)
# ================================================================

class FallbackEmbeddingEngine(EmbeddingEngine):
    """Last resort: deterministic hash-based pseudo-embeddings.

    This is NOT a quality embedding — it only provides deterministic
    vectors for basic similarity comparisons. It ensures the system
    never crashes due to missing embedding infrastructure.
    """

    def __init__(self, dim: int = 384):
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    async def embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        words = text.lower().split()

        for word in words:
            # Create multiple hash slots per word for richer representation
            h = hashlib.md5(word.encode()).digest()
            for i in range(min(len(h), self._dim)):
                vec[i] += h[i] / 255.0

            # Second hash for different bucket distribution
            h2 = hashlib.sha256(word.encode()).digest()
            offset = (h[0] + h[1]) % max(1, self._dim - len(h2))
            for i in range(min(len(h2), self._dim - offset)):
                vec[offset + i] += h2[i] / 255.0

        # L2 normalize
        norm = sum(v * v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]

        return vec


# ================================================================
# Embedding Provider (fallback chain orchestrator)
# ================================================================

class EmbeddingProvider:
    """Pluggable embedding provider with automatic fallback.

    Tries providers in order: local → remote → hash.
    Falls through gracefully on any error, logging each failure.

    Usage:
        provider = EmbeddingProvider()
        vec = await provider.embed("some text")
        dim = provider.dim  # dimensionality of active provider
    """

    def __init__(
        self,
        *,
        prefer_local: bool = True,
        prefer_remote: bool = True,
        local_model: str = "all-MiniLM-L6-v2",
        remote_model: str = "text-embedding-3-small",
        remote_api_key: Optional[str] = None,
        remote_base_url: Optional[str] = None,
        fallback_dim: int = 384,
    ):
        self._providers: list[tuple[str, EmbeddingEngine]] = []
        self._active_name: Optional[str] = None
        self._active_dim = fallback_dim

        # Build provider chain
        if prefer_local:
            try:
                self._providers.append(
                    ("local", LocalEmbeddingEngine(local_model))
                )
                logger.debug("Local embedding engine registered")
            except Exception as e:
                logger.debug("Local embedding not available: %s", e)

        if prefer_remote:
            api_key = remote_api_key or os.getenv("OPENAI_API_KEY")
            if api_key:
                try:
                    self._providers.append(
                        ("remote", RemoteEmbeddingEngine(
                            model=remote_model,
                            api_key=api_key,
                            base_url=remote_base_url,
                        ))
                    )
                    logger.debug("Remote embedding engine registered")
                except Exception as e:
                    logger.debug("Remote embedding not available: %s", e)

        # Always register fallback
        self._providers.append(
            ("fallback", FallbackEmbeddingEngine(dim=fallback_dim))
        )
        logger.info(
            "EmbeddingProvider initialized with %d providers: %s",
            len(self._providers),
            [name for name, _ in self._providers],
        )

    @property
    def dim(self) -> int:
        """Dimensionality of the currently active provider."""
        return self._active_dim

    @property
    def active_provider(self) -> str:
        """Name of the provider that will be used (or last successful)."""
        if self._active_name:
            return self._active_name
        return self._providers[0][0] if self._providers else "none"

    async def embed(self, text: str) -> list[float]:
        """Embed text, trying each provider in the fallback chain.

        Raises:
            RuntimeError: If ALL providers fail (should be extremely rare
                          since the fallback always works).
        """
        if not text:
            return [0.0] * self._active_dim

        last_error: Optional[Exception] = None

        for name, engine in self._providers:
            try:
                vec = await engine.embed(text)
                self._active_name = name
                self._active_dim = len(vec)
                return vec
            except Exception as e:
                logger.debug("Embedding provider '%s' failed: %s", name, e)
                last_error = e
                continue

        # Should never reach here because FallbackEmbeddingEngine always works
        raise RuntimeError(
            f"All embedding providers failed. Last error: {last_error}"
        )
