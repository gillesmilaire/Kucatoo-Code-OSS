"""
Domain Detector — Phase 7

Auto-detects the domain of a query using a hybrid approach:
  1. Keyword matching (fast path, deterministic)
  2. Embedding similarity (semantic, if embedder available)

The detector combines both signals with a weighted score and applies
a threshold to produce a confidence-rated result.

Implements:
  - AC-7.1 through AC-7.5: domain detection accuracy, latency, thresholding
  - AC-7.10: hybrid keyword + semantic retrieval boost
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Optional

from model_harness.domains.dtos import (
    DomainDefinition,
    DomainDetectionResult,
)

logger = logging.getLogger(__name__)

# Weight for keyword signal in combined score
KEYWORD_WEIGHT = 0.4
# Weight for embedding signal in combined score
EMBEDDING_WEIGHT = 0.6


class DomainDetector:
    """Auto-detect the domain of a query or conversation.

    Uses keyword matching as a fast first pass, then optionally
    uses embedding similarity for semantic detection. The two
    signals are combined with configurable weights.

    Args:
        domains: Dictionary of domain_id → DomainDefinition.
        embedding_provider: Optional EmbeddingProvider for semantic detection.
        keyword_weight: Weight of keyword signal (0–1).
        embedding_weight: Weight of embedding signal (0–1).
        fallback_threshold: Minimum confidence to return a domain.
    """

    def __init__(
        self,
        domains: dict[str, DomainDefinition],
        embedding_provider: Any = None,
        keyword_weight: float = KEYWORD_WEIGHT,
        embedding_weight: float = EMBEDDING_WEIGHT,
        fallback_threshold: float = 0.3,
    ) -> None:
        self.domains = domains
        self._embedder = embedding_provider
        self.keyword_weight = keyword_weight
        self.embedding_weight = embedding_weight
        self.fallback_threshold = fallback_threshold

        # Pre-compute domain reference embeddings (lazy, cached)
        self._domain_embeddings: dict[str, list[float]] = {}
        self._embeddings_initialized = False

    def set_embedding_provider(self, provider: Any) -> None:
        """Set or replace the embedding provider."""
        self._embedder = provider
        self._domain_embeddings.clear()
        self._embeddings_initialized = False

    async def detect(
        self,
        query: str,
        context: Optional[list[str]] = None,
    ) -> DomainDetectionResult:
        """Detect the most likely domain for a query.

        Combines keyword matching and embedding similarity. Returns
        the best-matching domain with its confidence score, or None
        if no domain clears the threshold.

        Args:
            query: The user query text.
            context: Optional list of prior thoughts/messages for context.

        Returns:
            DomainDetectionResult with domain, confidence, and all scores.

        Note:
            AC-7.5: Detection latency < 50ms (keyword + embedding pipeline).
            The keyword pass is O(n*m) where n = domains, m = keywords.
            The embedding pass adds one embedding API call + n cosine sims.
        """
        if not self.domains:
            return DomainDetectionResult()

        t_start = time.perf_counter()

        # Use full text = query + any context lines
        full_text = query
        if context:
            full_text = query + " " + " ".join(context[-3:])

        scores: dict[str, float] = {}

        # ── Phase 1: Keyword Matching (fast path) ──────────────────
        keyword_scores: dict[str, float] = {}
        for domain_id, domain in self.domains.items():
            ks = self._keyword_match(full_text, domain.keywords)
            keyword_scores[domain_id] = ks

        # ── Phase 2: Embedding Similarity (semantic path) ──────────
        embedding_scores: dict[str, float] = {}
        if self._embedder is not None:
            try:
                await self._ensure_domain_embeddings()
                query_emb = await self._embedder.embed(full_text)
                for domain_id, domain in self.domains.items():
                    domain_emb = self._domain_embeddings.get(domain_id)
                    if domain_emb:
                        sim = self._cosine_similarity(query_emb, domain_emb)
                        embedding_scores[domain_id] = sim
            except Exception as e:
                logger.debug("Embedding detection failed: %s", e)

        # ── Phase 3: Combine Scores ────────────────────────────────
        for domain_id in self.domains:
            kw = keyword_scores.get(domain_id, 0.0)
            emb = embedding_scores.get(domain_id, 0.0)

            if embedding_scores:
                # Both signals available — weighted combination
                combined = (
                    self.keyword_weight * kw
                    + self.embedding_weight * emb
                )
            else:
                # Only keyword signal
                combined = kw

            scores[domain_id] = combined

        # ── Phase 4: Select Best Match ─────────────────────────────
        if not scores or max(scores.values()) == 0:
            return DomainDetectionResult(all_scores=scores)

        best_domain_id = max(scores, key=scores.get)
        confidence = scores[best_domain_id]

        elapsed_ms = (time.perf_counter() - t_start) * 1000
        logger.debug(
            "Domain detection: query=%r → domain=%s confidence=%.3f (%.1fms)",
            query[:80], best_domain_id, confidence, elapsed_ms,
        )

        # Threshold check
        domain = self.domains[best_domain_id]
        threshold = domain.embedding_threshold
        if confidence < self.fallback_threshold:
            return DomainDetectionResult(
                all_scores=scores,
                confidence=confidence,
            )

        return DomainDetectionResult(
            domain_id=best_domain_id,
            domain=domain,
            confidence=confidence,
            all_scores=scores,
        )

    # ------------------------------------------------------------------ #
    # Internal Methods
    # ------------------------------------------------------------------ #

    async def _ensure_domain_embeddings(self) -> None:
        """Pre-compute and cache embeddings for all domain descriptions."""
        if self._embeddings_initialized or self._embedder is None:
            return

        for domain_id, domain in self.domains.items():
            ref_text = (
                f"{domain.name}: {domain.description} "
                + " ".join(domain.keywords)
            )
            try:
                emb = await self._embedder.embed(ref_text)
                self._domain_embeddings[domain_id] = emb
            except Exception as e:
                logger.debug("Failed to embed domain %s: %s", domain_id, e)

        self._embeddings_initialized = True

    def _keyword_match(self, text: str, keywords: list[str]) -> float:
        """Score text against keywords using density + coverage.

        Returns a normalized score in [0, 1].

        The score combines:
          - Hit density: fraction of keywords found in text
          - Coverage bonus: how many distinct keywords matched

        Args:
            text: The text to search.
            keywords: List of keywords to look for.

        Returns:
            Normalized score in [0, 1].
        """
        if not keywords:
            return 0.0

        text_lower = text.lower()
        matches = 0
        for kw in keywords:
            if kw.lower() in text_lower:
                matches += 1

        # Density: fraction of keywords found
        density = matches / len(keywords)

        # Boost: if many keywords match, increase confidence
        # Using a square-root curve so high coverage saturates gracefully
        boosted = density ** 0.5 if density > 0 else 0.0

        return min(boosted, 1.0)

    @staticmethod
    def _cosine_similarity(
        a: list[float], b: list[float]
    ) -> float:
        """Compute cosine similarity between two vectors.

        Uses pure-Python math to avoid numpy dependency in the hot path.
        Falls back to 0.0 for zero-norm vectors.
        """
        if not a or not b or len(a) != len(b):
            return 0.0

        dot = 0.0
        norm_a = 0.0
        norm_b = 0.0
        for i in range(len(a)):
            dot += a[i] * b[i]
            norm_a += a[i] * a[i]
            norm_b += b[i] * b[i]

        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0

        return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
