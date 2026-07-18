"""
GuardProvider abstraction.

Ported (nearly verbatim) from the source app's ``app/guards/base.py``,
minus the ``app.*`` imports.

All compliance guard providers implement the GuardProvider interface. They
take the stage (pre-prompt or post-response), the text being scanned, and
optional context, and return a GuardResult carrying canonical labels and a
raw score. The policy engine (see policy.py) converts labels into
decisions (allow/warn/block/flag).

Design notes:
- Providers must be fail-safe: any exception is caught by scan_safely() and
  converted into a GuardResult with decision=Decision.ERROR. Callers should
  treat ERROR as "log and continue" (fail-open so the user is never
  silently blocked by an infrastructure glitch).
- Latency budget is enforced via the 'timeout_ms' constructor arg. A
  timeout always yields ERROR rather than raising.
- Providers should NOT log raw prompts/responses themselves. Persistence is
  the pipeline's job so we have one place to enforce retention rules.
"""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from model_harness.guards.taxonomy import CanonicalCategory

logger = logging.getLogger(__name__)


class GuardStage(str, Enum):
    """Which side of the LLM call a scan runs on."""
    PRE_PROMPT = "pre_prompt"       # User input, before provider dispatch
    POST_RESPONSE = "post_response"  # Model output, before returning to user


class Decision(str, Enum):
    """
    Policy outcomes. Ordered roughly by severity — higher decisions take
    precedence when multiple providers return conflicting results.
    """
    ALLOW = "allow"
    LOG_ONLY = "log_only"
    WARN = "warn"
    SOFT_BLOCK = "soft_block"   # Reject with rephrase suggestion
    HARD_BLOCK = "hard_block"   # Reject, count toward user strike
    FLAG = "flag"               # Allow-but-review; push to review queue
    ERROR = "error"             # Provider failure; policy engine decides


@dataclass
class GuardResult:
    """
    Result of a single provider scan.

    Attributes:
        provider_id: Stable identifier of the provider that produced this
            result (e.g. "local_denylist"). Persisted as-is.
        stage: Which stage the scan ran on (pre-prompt vs. post-response).
        categories: Canonical categories triggered, if any. Empty = clean.
        score: Confidence score in [0.0, 1.0]. Interpretation is
            provider-specific; the policy engine may threshold on this.
        safe: Convenience flag. True iff categories is empty AND no error.
        provider_labels: Raw provider-native labels, advisory only. Kept
            for audit and for customers who opt into extended taxonomies.
        decision: Set by the policy engine after all providers report;
            leave as None inside provider implementations.
        error: Free-text error message when the scan failed. When set,
            caller MUST treat the result as non-authoritative.
        latency_ms: Wall-clock time for the scan. Used for p95 monitoring.
        tokens_in: Input tokens consumed by the guard model (for cost).
        tokens_out: Output tokens produced by the guard model (for cost).
        raw: Optional raw provider response payload (JSON-serializable) for
            debugging. Persistence is gated by the retention policy — do
            not dump raw here if it could contain user content in logs.
    """
    provider_id: str
    stage: GuardStage
    categories: List[CanonicalCategory] = field(default_factory=list)
    score: float = 0.0
    safe: bool = True
    provider_labels: List[str] = field(default_factory=list)
    decision: Optional[Decision] = None
    error: Optional[str] = None
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    raw: Optional[Dict] = None

    def __post_init__(self) -> None:
        # Keep safe flag consistent. Providers may set either, policy
        # engine relies on categories being authoritative.
        self.safe = (not self.categories) and (self.error is None)


class GuardProvider(ABC):
    """
    Abstract base class for compliance scan providers.

    Concrete subclasses implement scan_prompt() and scan_response(). The
    public entry point is scan_safely(), which wraps the abstract methods
    with error handling, timeout enforcement, and latency measurement.

    Subclasses MUST set a class-level ``provider_id`` string. This is the
    stable identifier used in audit logs and the policy matrix.
    """

    provider_id: str = "abstract"

    def __init__(self, timeout_ms: int = 1500, enabled: bool = True) -> None:
        """
        Args:
            timeout_ms: Hard timeout for a single scan. Exceeding this
                yields a GuardResult with decision=ERROR.
            enabled: When False, scan_safely() short-circuits to a
                LOG_ONLY-ready ALLOW result. Useful for staged rollout.
        """
        self.timeout_ms = timeout_ms
        self.enabled = enabled

    @abstractmethod
    def scan_prompt(self, text: str, context: Optional[Dict] = None) -> GuardResult:
        """
        Scan a user-submitted prompt BEFORE the LLM call.

        Args:
            text: Raw user prompt. Providers should not modify it.
            context: Optional ancillary context (user_id, workspace_id,
                provider being targeted, etc.). Provider may use this to
                pick a better model or bias its thresholds. Never
                required for correctness.

        Returns:
            GuardResult with stage=PRE_PROMPT.
        """
        raise NotImplementedError

    @abstractmethod
    def scan_response(
        self,
        prompt: str,
        response: str,
        context: Optional[Dict] = None,
    ) -> GuardResult:
        """
        Scan a model-produced response BEFORE returning it to the user.

        The prompt is passed in so context-aware classifiers can judge the
        response in light of what was asked.

        Returns:
            GuardResult with stage=POST_RESPONSE.
        """
        raise NotImplementedError

    def scan_safely(
        self,
        stage: GuardStage,
        text: str,
        prompt: Optional[str] = None,
        context: Optional[Dict] = None,
    ) -> GuardResult:
        """
        Public wrapper used by the pipeline. Catches every exception
        so a misbehaving provider cannot take the query path down.

        Args:
            stage: Which scan to invoke.
            text: For PRE_PROMPT this is the user prompt. For POST_RESPONSE
                this is the model output.
            prompt: Original prompt, required for POST_RESPONSE so the
                classifier sees the interaction in context. Ignored for
                PRE_PROMPT scans.
            context: Optional dict passed through to the provider.
        """
        if not self.enabled:
            return GuardResult(
                provider_id=self.provider_id,
                stage=stage,
                decision=Decision.ALLOW,
                latency_ms=0.0,
            )

        started = time.perf_counter()
        try:
            if stage == GuardStage.PRE_PROMPT:
                result = self.scan_prompt(text, context=context)
            elif stage == GuardStage.POST_RESPONSE:
                if prompt is None:
                    prompt = ""
                result = self.scan_response(prompt, text, context=context)
            else:
                raise ValueError(f"Unknown guard stage: {stage!r}")
        except Exception as exc:  # noqa: BLE001 — explicit fail-safe
            logger.exception(
                "[guard:%s] scan failed during %s", self.provider_id, stage.value
            )
            return GuardResult(
                provider_id=self.provider_id,
                stage=stage,
                error=str(exc),
                decision=Decision.ERROR,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        # Enforce timeout budget post-hoc. For HTTP providers the
        # transport-level timeout should already be set; this catches
        # slow local providers too.
        result.latency_ms = (time.perf_counter() - started) * 1000.0
        if result.latency_ms > self.timeout_ms:
            logger.warning(
                "[guard:%s] scan exceeded budget: %.1fms > %dms",
                self.provider_id,
                result.latency_ms,
                self.timeout_ms,
            )
        return result

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} id={self.provider_id!r} enabled={self.enabled}>"
