"""
Preference Learner (Phase 8) — Heuristic preference inference.

IMPORTANT — this is **not machine learning**. The PreferenceLearner
applies four hand-written heuristic rules to a user's InteractionRecord
history and proposes PreferenceUpdates. There is no trained model, no
gradient updates, and no statistical learning; each ``analyze()`` call
deterministically re-derives proposals from the current history. The
heuristics are:

  1. Model Affinity: most-used model becomes preferred, weighted by
     feedback (fixed +1.0 / -0.5 / +0.3 weights).
  2. Response Style: average response length bucketed by hardcoded
     char-length cutoffs (<200 concise, >800 verbose).
  3. Domain Affinity: most-discussed domain wins if it holds a >50%
     majority.
  4. Temperature Preference: inferred from hardcoded high/low-temp
     model-name sets.

It does NOT mutate the profile directly; the caller (UserProfiles
facade) applies updates with validation.

Design:
  - Stateless: Each analyze() call re-derives from history
  - Configurable thresholds for minimum evidence
  - Confidence scores in [0, 1] are a fixed linear formula over the
    evidence count — a hand-tuned proxy, not a measured probability
  - Explicit preferences always override learned ones
"""

from __future__ import annotations

import logging
from typing import Optional

from model_harness.user_profiles.dtos import (
    FeedbackType,
    InteractionRecord,
    PreferenceUpdate,
)

logger = logging.getLogger(__name__)

# Minimum interactions before we infer anything
MIN_EVIDENCE_THRESHOLD = 3

# Minimum confidence to propose a preference
MIN_CONFIDENCE = 0.3

# Confidence boost per piece of evidence above threshold
CONFIDENCE_BOOST = 0.05

# Maximum confidence cap
MAX_CONFIDENCE = 0.95

# Model temperature tiers (from Model-API.md)
_HIGH_TEMP_MODELS = {"k3.1-pro", "k3.1-pro-highspeed", "k3", "k3-256k",
                      "kimi-for-coding", "kimi-for-coding-highspeed"}
_LOW_TEMP_MODELS = {
    "glm-5.2", "GLM-5.2", "deepseek-v4-pro",
    "deepseek-flash", "MiniMax-M3", "qwen3.7-max", "qwen3.8-max",
}

# Positive feedback types for weighting
_POSITIVE_FEEDBACK = (
    FeedbackType.THUMBS_UP,
    FeedbackType.EXPLICIT_POSITIVE,
)


class PreferenceLearner:
    """Infers user preferences from interaction history via heuristics.

    Applies a fixed set of hand-written rules (see module docstring) to
    InteractionRecords and proposes PreferenceUpdates. Despite the name,
    no machine learning is involved — "learned" here means "inferred by
    deterministic heuristics".

    Args:
        min_evidence: Minimum data points needed before proposing.
        min_confidence: Minimum confidence to include a proposal.
    """

    def __init__(
        self,
        min_evidence: int = MIN_EVIDENCE_THRESHOLD,
        min_confidence: float = MIN_CONFIDENCE,
    ) -> None:
        self.min_evidence = min_evidence
        self.min_confidence = min_confidence

    # ------------------------------------------------------------------ #
    # Main Analysis
    # ------------------------------------------------------------------ #

    def analyze(
        self,
        records: list[InteractionRecord],
        explicit_preferences: Optional[dict] = None,
    ) -> list[PreferenceUpdate]:
        """Analyze interaction records and propose preference updates.

        Args:
            records: User's interaction history.
            explicit_preferences: Current explicit preferences (to skip).

        Returns:
            List of PreferenceUpdate proposals, sorted by confidence desc.
        """
        if not records:
            return []

        explicit_preferences = explicit_preferences or {}
        proposals: list[PreferenceUpdate] = []

        # Run each learning strategy
        proposals.extend(self._learn_model_preference(records, explicit_preferences))
        proposals.extend(self._learn_response_style(records, explicit_preferences))
        proposals.extend(self._learn_domain_preference(records, explicit_preferences))
        proposals.extend(self._learn_temperature(records, explicit_preferences))

        # Filter by minimum confidence
        proposals = [
            p for p in proposals
            if p.confidence >= self.min_confidence
            and p.evidence_count >= self.min_evidence
        ]

        # Sort by confidence descending
        proposals.sort(key=lambda p: p.confidence, reverse=True)

        logger.debug(
            "PreferenceLearner produced %d proposals from %d records",
            len(proposals), len(records),
        )
        return proposals

    # ------------------------------------------------------------------ #
    # Learning Strategies
    # ------------------------------------------------------------------ #

    def _learn_model_preference(
        self,
        records: list[InteractionRecord],
        explicit: dict,
    ) -> list[PreferenceUpdate]:
        """Learn preferred model from usage patterns and feedback.

        Strategy:
          - Count model usage
          - Weight by feedback (positive = +1, negative = -0.5)
          - Most-used positive model wins
        """
        if "model_preference" in explicit:
            return []

        model_scores: dict[str, float] = {}
        model_counts: dict[str, int] = {}

        for rec in records:
            if not rec.model_used:
                continue
            model_counts[rec.model_used] = (
                model_counts.get(rec.model_used, 0) + 1
            )
            score = model_scores.get(rec.model_used, 0.0)
            if rec.feedback in (
                FeedbackType.THUMBS_UP,
                FeedbackType.EXPLICIT_POSITIVE,
                FeedbackType.IMPLICIT_POSITIVE,
            ):
                score += 1.0
            elif rec.feedback in (
                FeedbackType.THUMBS_DOWN,
                FeedbackType.EXPLICIT_NEGATIVE,
            ):
                score -= 0.5
            else:
                score += 0.3  # Neutral use counts as mild positive
            model_scores[rec.model_used] = score

        if not model_scores:
            return []

        # Best model by weighted score
        best_model = max(model_scores, key=lambda k: model_scores[k])
        best_score = model_scores[best_model]
        best_count = model_counts[best_model]

        confidence = self._compute_confidence(best_count, best_score)

        if best_score <= 0:
            return []

        return [
            PreferenceUpdate(
                key="model_preference",
                value=best_model,
                confidence=confidence,
                source="learned",
                evidence_count=best_count,
            )
        ]

    def _learn_response_style(
        self,
        records: list[InteractionRecord],
        explicit: dict,
    ) -> list[PreferenceUpdate]:
        """Learn response style preference from average response length.

        Strategy:
          - Calculate average response character length
          - < 200 chars -> concise
          - 200-800 chars -> balanced
          - > 800 chars -> verbose
        """
        if "response_style" in explicit:
            return []

        responses = [r.response for r in records if r.response]
        if not responses:
            return []

        avg_len = sum(len(r) for r in responses) / len(responses)

        if avg_len < 200:
            style = "concise"
        elif avg_len > 800:
            style = "verbose"
        else:
            style = "balanced"

        # Only propose if there's a clear preference
        if style == "balanced":
            return []

        evidence = len(responses)
        confidence = self._compute_confidence(evidence, evidence)

        return [
            PreferenceUpdate(
                key="response_style",
                value=style,
                confidence=confidence,
                source="learned",
                evidence_count=evidence,
            )
        ]

    def _learn_domain_preference(
        self,
        records: list[InteractionRecord],
        explicit: dict,
    ) -> list[PreferenceUpdate]:
        """Learn preferred domain from interaction topics."""
        if "domain" in explicit:
            return []

        domains: dict[str, int] = {}
        for rec in records:
            if rec.domain:
                domains[rec.domain] = domains.get(rec.domain, 0) + 1

        if not domains:
            return []

        # Most frequent domain
        best_domain = max(domains, key=lambda k: domains[k])
        best_count = domains[best_domain]
        total = sum(domains.values())

        # Need domain to be majority (>50%)
        if best_count / total < 0.5:
            return []

        confidence = self._compute_confidence(best_count, total)

        return [
            PreferenceUpdate(
                key="domain",
                value=best_domain,
                confidence=confidence,
                source="learned",
                evidence_count=best_count,
            )
        ]

    def _learn_temperature(
        self,
        records: list[InteractionRecord],
        explicit: dict,
    ) -> list[PreferenceUpdate]:
        """Learn temperature preference from model affinity.

        Strategy:
          - If user prefers high-temperature models (kimi, 1.0),
            infer temperature preference as high.
          - If user prefers low-temperature models (glm, deepseek, 0.2),
            infer temperature preference as low.
        """
        if "temperature" in explicit:
            return []

        high_count, low_count = self._tally_model_temp(records)

        if high_count == 0 and low_count == 0:
            return []

        # Need clear majority
        total = high_count + low_count
        if total < self.min_evidence:
            return []

        if high_count > low_count * 1.5:
            temp_value = "high"
            evidence = high_count
        elif low_count > high_count * 1.5:
            temp_value = "low"
            evidence = low_count
        else:
            return []

        confidence = self._compute_confidence(evidence, total)

        return [
            PreferenceUpdate(
                key="temperature",
                value=temp_value,
                confidence=confidence,
                source="learned",
                evidence_count=evidence,
            )
        ]

    def _tally_model_temp(
        self,
        records: list[InteractionRecord],
    ) -> tuple[int, int]:
        """Tally model usage counts weighted by feedback.

        Returns:
            (high_count, low_count) — each interaction counts 1,
            or 2 if the user gave positive feedback.
        """
        high_count = 0
        low_count = 0
        for rec in records:
            weight = 2 if rec.feedback in _POSITIVE_FEEDBACK else 1
            if rec.model_used in _HIGH_TEMP_MODELS:
                high_count += weight
            elif rec.model_used in _LOW_TEMP_MODELS:
                low_count += weight
        return high_count, low_count

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _compute_confidence(
        self,
        evidence_count: int,
        raw_score: float,
    ) -> float:
        """Compute confidence from evidence count and raw score.

        Formula:
          confidence = min(MAX, base + boost * (evidence - threshold))
          base = 0.4 (start with moderate confidence)

        Args:
            evidence_count: Number of supporting data points.
            raw_score: Aggregate score (used as sanity check).

        Returns:
            Confidence in [0, 1].
        """
        base = 0.4
        if evidence_count <= 0:
            return 0.0

        extra = max(0, evidence_count - self.min_evidence)
        confidence = base + CONFIDENCE_BOOST * extra
        return min(confidence, MAX_CONFIDENCE)
