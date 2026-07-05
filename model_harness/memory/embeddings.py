"""
Embedding Provider (Phase 4) — Pluggable embedding with automatic fallback.

Architecture:
  EmbeddingProvider  (orchestrator — tries providers in priority order)
    ├── LocalEmbeddingEngine   (sentence-transformers, 384-dim)
    ├── RemoteEmbeddingEngine  (OpenAI-compatible embedding API)
    └── FallbackEmbeddingEngine (hash-based, always works, low quality)

The fallback chain ensures embeddings are always available, even offline.
Quality: Local > Remote > Fallback.

Usage:
    provider = EmbeddingProvider()
    vec = await provider.embed("Hello world")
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
# Abstract Base
# ================================================================

class EmbeddingEngine(ABC):
    """Abstract interface for an embedding backend."""

    @abstractmethod
    async def embed(self, text: str) -> list[float]:
        """Embed text into a fixed-dimensional vector."""
        ...

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Return the output dimensionality of this engine."""
        ...

    @property
    def name(self) -> str:
        """Human-readable name for logging."""
        return type(self).__name__


# ================================================================
# Local Embedding (sentence-transformers)
# ================================================================

class LocalEmbeddingEngine(EmbeddingEngine):
    """Uses sentence-transformers for local embedding.

    Model: all-MiniLM-L6-v2 (384-dim) by default.
    Downloads the model on first use (~80MB).
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self._model_name = model_name
        self._model = None
        self._dim: Optional[int] = None
        self._load_model()

    def _load_model(self) -> None:
        try:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name)
            # Determine dimension from a dummy embed
            test_vec = self._model.encode("test")
            self._dim = len(test_vec)
            logger.info(
                "LocalEmbeddingEngine loaded '%s' (dim=%d)",
                self._model_name,
                self._dim,
            )
        except ImportError:
            raise ImportError(
                "sentence-transformers not installed. "
                "Install with: pip install sentence-transformers"
            )
        except Exception as e:
            raise RuntimeError(
                f"Failed to load sentence-transformers model "
                f"'{self._model_name}': {e}"
            )

    @property
    def dimension(self) -> int:
        return self._dim or 384

    async def embed(self, text: str) -> list[float]:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None, self._model.encode, text
        )
        return result.tolist()


# ================================================================
# Remote Embedding (OpenAI-compatible API)
# ================================================================

class RemoteEmbeddingEngine(EmbeddingEngine):
    """Uses an OpenAI-compatible embedding API endpoint.

    Expects an OpenAI SDK client (or compatible) configured with
    base_url and api_key for the embedding endpoint.
    """

    def __init__(
        self,
        model: str = "text-embedding-3-small",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        dimension: int = 1536,
    ):
        self._model = model
        self._dim = dimension
        self._client = None
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY")
        self._base_url = base_url

        if not self._api_key:
            raise ValueError(
                "RemoteEmbeddingEngine requires OPENAI_API_KEY or api_key param"
            )

        try:
            from openai import OpenAI

            kwargs = {"api_key": self._api_key}
            if self._base_url:
                kwargs["base_url"] = self._base_url
            self._client = OpenAI(**kwargs)
            logger.info(
                "RemoteEmbeddingEngine initialized with model='%s'", self._model
            )
        except ImportError:
            raise ImportError("openai package not installed")

    @property
    def dimension(self) -> int:
        return self._dim

    async def embed(self, text: str) -> list[float]:
        loop = asyncio.get_event_loop()

        def _do_embed():
            response = self._client.embeddings.create(
                model=self._model,
                input=text,
            )
            return response.data[0].embedding

        result = await loop.run_in_executor(None, _do_embed)
        # Update dimension from actual response if different
        if len(result) != self._dim:
            self._dim = len(result)
        return result


# ================================================================
# Fallback Embedding (hash-based, no dependencies)
# ================================================================

class FallbackEmbeddingEngine(EmbeddingEngine):
    """Last-resort hash-based embedding.

    Produces a deterministic, normalized 384-dim vector from text.
    Quality is poor for semantic similarity but always works —
    essential for graceful degradation and offline testing.
    """

    def __init__(self, dimension: int = 384):
        self._dim = dimension

    @property
    def dimension(self) -> int:
        return self._dim

    async def embed(self, text: str) -> list[float]:
        dim = self._dim
        vec = [0.0] * dim

        words = text.lower().split()
        for word in words:
            h = hashlib.md5(word.encode("utf-8")).digest()
            for i in range(min(len(h), dim)):
                vec[i] += h[i] / 255.0

        # L2 normalize
        norm = sum(v * v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


# ================================================================
# Provider Orchestrator (with fallback chain)
# ================================================================

class EmbeddingProvider:
    """Pluggable embedding provider with automatic fallback chain.

    Tries providers in priority order:
      1. Local (sentence-transformers)  — best quality, no API cost
      2. Remote (OpenAI API)            — good quality, requires API key
      3. Fallback (hash-based)          — always works, low quality

    Usage:
        provider = EmbeddingProvider()
        vec = await provider.embed("Hello world")  # 384-dim vector

        # Force a specific engine:
        provider = EmbeddingProvider(force_engine="fallback")
    """

    def __init__(
        self,
        force_engine: Optional[str] = None,
        remote_model: str = "text-embedding-3-small",
        local_model: str = "all-MiniLM-L6-v2",
        embedding_dim: int = 384,
    ):
        self._providers: list[EmbeddingEngine] = []
        self._active_dim = embedding_dim

        if force_engine:
            # User explicitly requested a single engine
            engine = self._create_engine(
                force_engine, local_model, remote_model, embedding_dim
            )
            if engine:
                self._providers.append(engine)
                self._active_dim = engine.dimension
        else:
            # Build fallback chain: local → remote → fallback
            self._load_providers(local_model, remote_model, embedding_dim)

        if not self._providers:
            # Absolute last resort
            self._providers.append(FallbackEmbeddingEngine(embedding_dim))

    def _load_providers(
        self,
        local_model: str,
        remote_model: str,
        embedding_dim: int,
    ) -> None:
        """Build the provider chain: local → remote → fallback."""

        # 1. Try local (sentence-transformers)
        try:
            engine = LocalEmbeddingEngine(model_name=local_model)
            self._providers.append(engine)
            self._active_dim = engine.dimension
            logger.info("Embedding chain: local engine loaded")
        except Exception as e:
            logger.debug("Local embedding engine not available: %s", e)

        # 2. Try remote (OpenAI API)
        if os.environ.get("OPENAI_API_KEY"):
            try:
                engine = RemoteEmbeddingEngine(model=remote_model)
                self._providers.append(engine)
                logger.info("Embedding chain: remote engine loaded")
            except Exception as e:
                logger.debug("Remote embedding engine not available: %s", e)

        # 3. Always add fallback
        fallback = FallbackEmbeddingEngine(embedding_dim)
        self._providers.append(fallback)
        logger.info(
            "Embedding chain ready: %d providers (%s)",
            len(self._providers),
            ", ".join(p.name for p in self._providers),
        )

    def _create_engine(
        self,
        engine_type: str,
        local_model: str,
        remote_model: str,
        embedding_dim: int,
    ) -> Optional[EmbeddingEngine]:
        """Create a single engine by type name."""
        engine_type = engine_type.lower().strip()
        if engine_type == "local":
            try:
                return LocalEmbeddingEngine(model_name=local_model)
            except Exception:
                return None
        elif engine_type == "remote":
            try:
                return RemoteEmbeddingEngine(model=remote_model)
            except Exception:
                return None
        elif engine_type == "fallback":
            return FallbackEmbeddingEngine(embedding_dim)
        return None

    @property
    def dimension(self) -> int:
        """Return the dimensionality of the active engine."""
        return self._active_dim

    @property
    def available_engines(self) -> list[str]:
        """Return names of all loaded engines in priority order."""
        return [p.name for p in self._providers]

    async def embed(self, text: str) -> list[float]:
        """Embed text using the first available provider.

        Falls through the chain on failure. If all providers fail,
        raises RuntimeError.
        """
        if not text:
            return [0.0] * self._active_dim

        last_error = None
        for provider in self._providers:
            try:
                result = await provider.embed(text)
                self._active_dim = len(result)
                return result
            except Exception as e:
                logger.debug(
                    "Embedding engine '%s' failed: %s. Trying next.",
                    provider.name,
                    e,
                )
                last_error = e
                continue

        raise RuntimeError(
            f"All {len(self._providers)} embedding providers failed. "
            f"Last error: {last_error}"
        )

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Embed multiple texts concurrently.

        Args:
            texts: List of text strings to embed.

        Returns:
            List of embedding vectors, one per input text.
        """
        tasks = [self.embed(t) for t in texts]
        return await asyncio.gather(*tasks)
