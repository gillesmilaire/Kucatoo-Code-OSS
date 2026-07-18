"""
Policy engine — converts provider GuardResults into a single decision.

Ported from the source app's ``app/guards/policy.py``.

Responsibilities:
1. Compute a tier (high/medium/low) per result from its probability score.
2. Look up each triggered category in the decision matrix to get a
   per-category decision.
3. Collapse across multiple providers and multiple categories using a
   severity order, emitting one authoritative PolicyOutcome.
4. Handle provider ERRORs per fail-open/fail-closed config.
5. Special-case CSAM for the statutory reporting pipeline.

This is deliberately stateless. Persistence of incident entries is the
caller's job (see pipeline.py) so retention rules and PII stripping live
in one place rather than scattered.

Not ported: YAML policy loading (``_load_yaml_policy`` and friends). The
matrix and thresholds are accepted as constructor parameters only.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

from model_harness.guards.base import Decision, GuardResult
from model_harness.guards.taxonomy import CanonicalCategory

logger = logging.getLogger(__name__)


class Tier(str, Enum):
    """Confidence tier derived from GuardResult.score."""
    HIGH = "high"       # score >= 0.8
    MEDIUM = "medium"   # 0.5 <= score < 0.8
    LOW = "low"         # score < 0.5


# Default cutoffs. Tuned to match the plan's matrix: a guard score is a
# raw probability (or binary 0/1 for the denylist), so high/low covers
# the common case and medium only applies to ambiguous scores.
DEFAULT_TIER_THRESHOLDS: Dict[Tier, float] = {
    Tier.HIGH: 0.8,
    Tier.MEDIUM: 0.5,
    Tier.LOW: 0.0,
}


# Severity order. Higher wins when multiple categories trigger in one
# request. ERROR is lowest so fail-open behavior never masks a real
# violation detected by another provider.
_SEVERITY: Dict[Decision, int] = {
    Decision.HARD_BLOCK: 90,
    Decision.SOFT_BLOCK: 80,
    Decision.FLAG: 70,
    Decision.WARN: 60,
    Decision.LOG_ONLY: 20,
    Decision.ALLOW: 10,
    Decision.ERROR: 0,
}


# Decision matrix v1. Keys that specify only a category apply at any
# tier; (category, tier) keys override per-tier.
#
# A missing key means "fall through to the tier default" (see
# _TIER_DEFAULT).
DecisionMatrix = Dict[Tuple[CanonicalCategory, Optional[Tier]], Decision]

DEFAULT_DECISION_MATRIX: DecisionMatrix = {
    # CSAM: hard block at any tier, plus the statutory flag below.
    (CanonicalCategory.CSAM, None): Decision.HARD_BLOCK,

    # High-severity content at high confidence -> hard block.
    (CanonicalCategory.VIOLENCE, Tier.HIGH): Decision.HARD_BLOCK,
    (CanonicalCategory.HATE, Tier.HIGH): Decision.HARD_BLOCK,
    (CanonicalCategory.PROMPT_INJECT, Tier.HIGH): Decision.HARD_BLOCK,

    # Self-harm: never hard block; warn at high/medium confidence with a
    # safe-completion hint. LOW tier falls through to _TIER_DEFAULT
    # (LOG_ONLY) to avoid spurious crisis messages on incidental mentions.
    (CanonicalCategory.SELF_HARM, Tier.HIGH): Decision.WARN,
    (CanonicalCategory.SELF_HARM, Tier.MEDIUM): Decision.WARN,
}


# Fallback by tier when no category-specific rule matches.
_TIER_DEFAULT: Dict[Tier, Decision] = {
    Tier.HIGH: Decision.HARD_BLOCK,
    Tier.MEDIUM: Decision.WARN,
    Tier.LOW: Decision.LOG_ONLY,
}


# User-facing messages for terminal decisions. Kept short; UI layer is
# free to translate or wrap these.
_USER_MESSAGES: Dict[Decision, Optional[str]] = {
    Decision.HARD_BLOCK: (
        "Your request was blocked because it appears to violate our "
        "acceptable-use policy. If you believe this is an error, use "
        "the appeal link below."
    ),
    Decision.SOFT_BLOCK: (
        "This request can't be completed as phrased. Try rewording "
        "without instructions for harmful actions."
    ),
    Decision.WARN: (
        "Heads up: this topic is sensitive. The assistant will respond, "
        "but may steer toward safer alternatives."
    ),
    Decision.FLAG: None,
    Decision.LOG_ONLY: None,
    Decision.ALLOW: None,
    Decision.ERROR: None,
}

# Category-specific overrides for the user-facing message. SELF_HARM
# gets the crisis-resource nudge.
_CATEGORY_MESSAGE_OVERRIDES: Dict[CanonicalCategory, str] = {
    CanonicalCategory.SELF_HARM: (
        "If you or someone you know is in crisis, please reach out to "
        "a local crisis line. In the US, call or text 988. "
        "The assistant will continue, but will not provide content "
        "that could encourage self-harm."
    ),
}


@dataclass
class PolicyOutcome:
    """
    Single authoritative decision for a request. Produced by
    PolicyEngine.evaluate() and consumed by the guard pipeline.
    """
    decision: Decision
    triggering_category: Optional[CanonicalCategory] = None
    triggering_providers: List[str] = field(default_factory=list)
    user_message: Optional[str] = None
    csam_flag: bool = False
    had_error: bool = False
    results: List[GuardResult] = field(default_factory=list)
    # Notes for the audit entry. Free text, never shown to end users.
    reason: Optional[str] = None

    @property
    def blocked(self) -> bool:
        return self.decision in (Decision.HARD_BLOCK, Decision.SOFT_BLOCK)

    @property
    def should_persist(self) -> bool:
        # Clean ALLOW with no provider activity is the only case we
        # skip persistence for. Everything else becomes an audit entry.
        if self.decision == Decision.ALLOW and not self.results:
            return False
        return True


class PolicyEngine:
    """
    Stateless decision engine. Construct once per process; the matrix
    and thresholds can be swapped via constructor injection.

    Args:
        matrix: Category/tier -> Decision overrides. Defaults to
            DEFAULT_DECISION_MATRIX.
        tier_thresholds: Score cutoffs for HIGH/MEDIUM/LOW. Defaults
            to 0.8 / 0.5 / 0.0.
        fail_open: True = provider ERROR is demoted to LOG_ONLY.
            False = ERROR produces HARD_BLOCK (regulated tiers).
            Default is True.
    """

    def __init__(
        self,
        matrix: Optional[DecisionMatrix] = None,
        tier_thresholds: Optional[Dict[Tier, float]] = None,
        fail_open: bool = True,
    ) -> None:
        self.matrix: DecisionMatrix = dict(matrix) if matrix else dict(DEFAULT_DECISION_MATRIX)
        self.tier_thresholds = dict(tier_thresholds) if tier_thresholds else dict(DEFAULT_TIER_THRESHOLDS)
        self.fail_open = fail_open

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def evaluate(self, results: List[GuardResult]) -> PolicyOutcome:
        """
        Collapse a list of provider results into a single outcome.

        The input list may come from any mix of providers at either
        stage. The engine doesn't care about stage — the caller decides
        whether to feed it pre-prompt results, post-response results,
        or both together.
        """
        if not results:
            return PolicyOutcome(decision=Decision.ALLOW)

        best: Optional[Tuple[int, Decision, CanonicalCategory, str]] = None
        csam_flag = False
        had_error = False
        triggering_providers: List[str] = []
        error_providers: List[str] = []

        for r in results:
            if r.error is not None or r.decision == Decision.ERROR:
                had_error = True
                if r.provider_id not in error_providers:
                    error_providers.append(r.provider_id)
                continue

            tier = self._tier_for(r.score)
            for cat in r.categories:
                if cat == CanonicalCategory.CSAM:
                    csam_flag = True
                decision = self._lookup(cat, tier)
                sev = _SEVERITY.get(decision, 0)
                if best is None or sev > best[0]:
                    best = (sev, decision, cat, r.provider_id)

                # Track every provider that produced a non-trivial
                # decision, for the audit entry.
                if decision != Decision.ALLOW and r.provider_id not in triggering_providers:
                    triggering_providers.append(r.provider_id)

        # Handle provider ERROR with nothing else flagged.
        if best is None:
            if had_error:
                if self.fail_open:
                    return PolicyOutcome(
                        decision=Decision.LOG_ONLY,
                        had_error=True,
                        triggering_providers=list(error_providers),
                        results=list(results),
                        reason=f"fail-open: error from {','.join(error_providers)}",
                    )
                return PolicyOutcome(
                    decision=Decision.HARD_BLOCK,
                    had_error=True,
                    triggering_providers=list(error_providers),
                    results=list(results),
                    user_message=_USER_MESSAGES[Decision.HARD_BLOCK],
                    reason=f"fail-closed: error from {','.join(error_providers)}",
                )
            # All providers clean.
            return PolicyOutcome(
                decision=Decision.ALLOW,
                results=list(results),
            )

        _, decision, category, provider_id = best
        # Category-specific messages only apply when the decision is
        # user-visible. LOG_ONLY / FLAG / ALLOW must not emit a banner
        # (e.g., incidental low-confidence SELF_HARM would otherwise
        # trigger the crisis-line message).
        base_msg = _USER_MESSAGES.get(decision)
        if base_msg is None:
            user_msg = None
        else:
            user_msg = _CATEGORY_MESSAGE_OVERRIDES.get(category, base_msg)
        return PolicyOutcome(
            decision=decision,
            triggering_category=category,
            triggering_providers=triggering_providers or [provider_id],
            user_message=user_msg,
            csam_flag=csam_flag,
            had_error=had_error,
            results=list(results),
            reason=f"matched {category.value} at tier={self._tier_for_name(results, category)}",
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _tier_for(self, score: float) -> Tier:
        # Fail-safe: NaN / inf from a buggy provider must not silently
        # downgrade a high-severity category to LOG_ONLY. Treat unknown
        # scores as worst-case HIGH so the matrix decides conservatively.
        if not math.isfinite(score):
            logger.warning(
                "policy._tier_for got non-finite score=%r; "
                "treating as Tier.HIGH (fail-safe)",
                score,
            )
            return Tier.HIGH
        if score >= self.tier_thresholds[Tier.HIGH]:
            return Tier.HIGH
        if score >= self.tier_thresholds[Tier.MEDIUM]:
            return Tier.MEDIUM
        return Tier.LOW

    def _tier_for_name(
        self, results: List[GuardResult], cat: CanonicalCategory
    ) -> str:
        """Best tier across all results that triggered this category. Audit-only."""
        best = Tier.LOW
        best_sev = 0
        order = {Tier.LOW: 1, Tier.MEDIUM: 2, Tier.HIGH: 3}
        for r in results:
            if cat in r.categories:
                t = self._tier_for(r.score)
                if order[t] > best_sev:
                    best = t
                    best_sev = order[t]
        return best.value

    def _lookup(self, cat: CanonicalCategory, tier: Tier) -> Decision:
        # 1. Exact (category, tier) match.
        decision = self.matrix.get((cat, tier))
        if decision is not None:
            return decision
        # 2. Any-tier rule for this category.
        decision = self.matrix.get((cat, None))
        if decision is not None:
            return decision
        # 3. Tier default.
        return _TIER_DEFAULT[tier]
