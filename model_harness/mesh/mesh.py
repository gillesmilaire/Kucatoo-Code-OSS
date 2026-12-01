"""
Provider Mesh — Main Orchestrator (Phase 1).

The ProviderMesh sits between the ModelHarness and the adapters, making
intelligent routing decisions about where to send each request based on
configurable policies.

Responsibilities:
  1. Auto-detect query profile (complexity, tool needs, token estimation)
  2. Select a routing strategy
  3. Filter candidates by health + capability
  4. Execute with automatic fallback on failure
  5. Track cost and latency metrics
  6. Export health status

Key flows:
  - mesh.query() → streaming response with automatic fallback
  - mesh.query_complete() → non-streaming complete response
  - mesh.health() → health status for all providers
  - mesh.get_session_cost() → session-level cost tracking
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any, AsyncIterator, Optional

from model_harness.core.interfaces import (
    QueryResponse,
    RoutingStrategy,
    Message,
    MessageRole,
)
from model_harness.memory.dtos import estimate_tokens
from model_harness.mesh.adapter import OpenAIAdapter, normalize_reasoning_effort
from model_harness.mesh.cost_tracker import CostTracker
from model_harness.mesh.dtos import MeshConfig, QueryProfile, RoutingDecision
from model_harness.mesh.failures import QUOTA, TRANSPORT, should_failover
from model_harness.mesh.health import HealthChecker
from model_harness.mesh.strategies import (
    ABTestStrategy,
    CapabilityMatchStrategy,
    CostAwareStrategy,
    FirstAvailableStrategy,
    LeastCostStrategy,
    LeastLatencyStrategy,
    RoundRobinStrategy,
    WeightedStrategy,
)

logger = logging.getLogger(__name__)

#: How many characters of a streaming response are held back before anything is
#: shown to the customer. A provider failure inside this window can be retried
#: or replaced invisibly; past it, the output is real and must not be
#: duplicated. See ``ProviderMesh._execute_with_fallback``.
DEFAULT_PREFIX_BUFFER_CHARS = 200

#: Failure kinds that will not clear by waiting, so the same endpoint is not
#: re-asked. ``RATE_LIMIT`` is deliberately absent: a 429 means "busy", and a
#: short backoff on the same provider is usually cheaper and faster than
#: switching models.
_FAIL_FAST_KINDS = frozenset({TRANSPORT, QUOTA, "model_missing"})


def retry_delay_for(kind: str, attempt: int, base_delay: float) -> float | None:
    """Seconds to wait before re-asking the SAME endpoint.

    ``None`` means "do not retry this endpoint at all" — the caller breaks out
    and moves to the next candidate. ``0.0`` means "retry immediately" (a
    backoff of zero is a legitimate configuration).
    """
    if kind in _FAIL_FAST_KINDS:
        return None
    return base_delay * (2 ** attempt)


# HTTP statuses that can never heal by retrying the same model with the
# same credentials — skip the backoff loop and fall through immediately.
_NON_RETRYABLE_STATUSES = frozenset({401, 403})


def _is_non_retryable(exc: BaseException) -> bool:
    """Whether retrying ``exc`` with the same model can never succeed.

    Currently: authentication/permission failures (HTTP 401/403). Walks the
    cause/context chain because adapters may wrap provider errors (e.g. the
    RuntimeError raised by the capability-strip retry).
    """
    cur: Optional[BaseException] = exc
    for _ in range(5):  # bounded walk; chains can in principle cycle
        if cur is None:
            return False
        status = getattr(cur, "status_code", None)
        if status is None:
            status = getattr(getattr(cur, "response", None), "status_code", None)
        if status in _NON_RETRYABLE_STATUSES:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _cfg_key_is_placeholder(cfg: Any) -> bool:
    """True when the config's resolved API key is a template placeholder.
    Tolerant of foreign registry entries that lack the method."""
    fn = getattr(cfg, "key_is_placeholder", None)
    return bool(fn and fn())


class AllProvidersExhaustedError(Exception):
    """Raised when all models in the fallback chain fail.

    AC-1.9
    """

    def __init__(self, models_tried: list[str], errors: list[str]):
        self.code = "ALL_PROVIDERS_EXHAUSTED"
        self.models_tried = models_tried
        self.errors = errors
        message = (
            f"All {len(models_tried)} models failed. "
            f"Models tried: {models_tried}. "
            f"Errors: {errors}"
        )
        super().__init__(message)


class ProviderMesh:
    """Intelligent routing layer wrapping multiple adapters.

    Implements the IProviderMesh protocol from Phase 0.
    """

    def __init__(
        self,
        harness: Any,
        config: Optional[MeshConfig] = None,
    ):
        """Initialize the provider mesh.

        Args:
            harness: The ModelHarness instance from Phase 0.
            config: Optional mesh configuration. If None, uses defaults.
        """
        self.harness = harness
        self.config = config or MeshConfig()

        # Core components
        self.cost_tracker = CostTracker()
        self.health_checker = HealthChecker(
            self,
            interval_sec=self.config.health_check_interval_sec,
        )
        self.health_checker.configure(
            failure_threshold=self.config.circuit_breaker_failure_threshold,
            recovery_timeout_sec=self.config.circuit_breaker_recovery_timeout_sec,
            half_open_max_requests=self.config.circuit_breaker_half_open_max_requests,
        )
        self._latency_tracker = LeastLatencyStrategy()

        # Apply budgets from config
        for model_id, budget in self.config.daily_budgets.items():
            self.cost_tracker.set_budget(model_id, budget)
        self.cost_tracker.set_monthly_hard_cap(self.config.monthly_hard_cap)

        # Strategy registry
        self._strategies: dict[str, Any] = {}
        self._register_default_strategies()

        # Per-provider adapter cache
        self._adapters: dict[str, OpenAIAdapter] = {}

        # Routing decision history (for observability)
        self._decision_log: list[RoutingDecision] = []

        #: Cross-provider failover record for the most recent streaming query:
        #: ``None`` when the first candidate served it. Read by the SSE layer so
        #: a substitution is never silent (owner decision D4).
        self._last_failover: Optional[dict] = None

        # Last successful model and usage (for query_complete metadata)
        self._last_successful_model: Optional[str] = None
        self._last_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }
        self._last_cost: float = 0.0

    def _register_default_strategies(self) -> None:
        """Register all built-in routing strategies."""
        self._strategies[RoutingStrategy.FIRST_AVAILABLE.value] = FirstAvailableStrategy()
        self._strategies[RoutingStrategy.ROUND_ROBIN.value] = RoundRobinStrategy()
        self._strategies[RoutingStrategy.LEAST_COST.value] = LeastCostStrategy()
        self._strategies[RoutingStrategy.LEAST_LATENCY.value] = self._latency_tracker
        self._strategies[RoutingStrategy.CAPABILITY_MATCH.value] = CapabilityMatchStrategy(
            routing_rules=self.config.routing_rules
        )
        self._strategies[RoutingStrategy.COST_AWARE.value] = CostAwareStrategy()
        self._strategies[RoutingStrategy.WEIGHTED.value] = WeightedStrategy()
        self._strategies[RoutingStrategy.A_B_TEST.value] = ABTestStrategy()

        # Configure A/B test splits from config
        if self.config.ab_test_splits:
            for _name, splits in self.config.ab_test_splits.items():
                ab_strategy = self._strategies.get(
                    RoutingStrategy.A_B_TEST.value
                )
                if isinstance(ab_strategy, ABTestStrategy):
                    ab_strategy.splits = splits
                    break

    def register_strategy(self, name: str, strategy: Any) -> None:
        """Register a custom routing strategy.

        Args:
            name: Strategy name (must match a RoutingStrategy enum value).
            strategy: Object implementing the RouterStrategy protocol.
        """
        self._strategies[name] = strategy

    def set_strategy_config(self, strategy_name: str, **kwargs: Any) -> None:
        """Dynamically update a strategy's configuration.

        Useful for testing (e.g., setting weights, splits).

        Args:
            strategy_name: The strategy to configure.
            **kwargs: Attributes to set on the strategy object.
        """
        strategy = self._strategies.get(strategy_name)
        if strategy is None:
            raise ValueError(f"Unknown strategy: {strategy_name}")
        for key, value in kwargs.items():
            if hasattr(strategy, key):
                setattr(strategy, key, value)

    # ----------------------------------------------------------
    # IProviderMesh Protocol Implementation
    # ----------------------------------------------------------

    def get_available_models(self) -> list[Any]:
        """Return the canonical model configs from the harness registry.

        Retired-name aliases resolve in the registry but share their
        canonical config, so they are collapsed here — the router must
        never see the same model three times.
        """
        return list(
            {cfg.model_id: cfg for cfg in self.harness.registry.values()}.values()
        )

    async def health_check(self, model_id: str) -> bool:
        """Check if a specific model/provider is reachable.

        Returns:
            True if the model is healthy (circuit breaker allows traffic).
        """
        return self.health_checker.is_healthy(model_id)

    def health(self) -> dict[str, str]:
        """Get health status for all providers.

        AC-1.23: returns {"model_id": "healthy"|"degraded"|"down"}
        """
        return self.health_checker.health_status()

    def get_session_cost(self, session_id: str) -> float:
        """Get cumulative cost for a session.

        AC-1.14
        """
        return self.cost_tracker.get_session_cost(session_id)

    def get_routing_decisions(self) -> list[RoutingDecision]:
        """Return log of recent routing decisions for observability."""
        return list(self._decision_log)

    async def start_health_checks(self) -> None:
        """Start the background health-check loop (AC-1.23).

        Opt-in: does nothing unless ``config.enable_proactive_health_checks``
        is True (the default is False). The loop pings every provider every
        ``health_check_interval_sec``, which costs API quota while idle
        (~10K calls/day for 7 models at 60s). Health is still tracked
        REACTIVELY from real query traffic (record_success/record_failure
        fire on every actual request), so circuit-breaker state stays
        accurate without the loop. Set the flag True only if you want
        proactive reachability checks (e.g. for cold-start detection).

        Safe to call multiple times — the HealthChecker is itself idempotent.
        """
        if not self.config.enable_proactive_health_checks:
            return
        await self.health_checker.start()

    async def _ensure_health_checks_started(self) -> None:
        """Lazily start the proactive health-check loop on first use.

        Opt-in: does nothing unless ``config.enable_proactive_health_checks``
        is True. The loop pings every provider periodically, which costs API
        quota while idle. Health is still tracked REACTIVELY from real query
        traffic (record_success/record_failure fire on every actual request)
        regardless of this setting, so circuit-breaker state stays accurate
        without the loop.
        """
        if not self.config.enable_proactive_health_checks:
            return
        if not getattr(self.health_checker, "_running", False):
            try:
                await self.health_checker.start()
            except RuntimeError:
                # No running loop yet (e.g. construction-time call);
                # the loop will start on the first real query.
                pass

    # ----------------------------------------------------------
    # Query Execution
    # ----------------------------------------------------------

    async def query(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        strategy: Optional[str] = None,
        profile: Optional[QueryProfile] = None,
        fallback_models: Optional[list[str]] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Route query through the mesh with automatic fallback.

        Streams text chunks. If the primary model fails, automatically
        falls through the fallback chain.

        Args:
            prompt: The user prompt.
            model_id: If set, bypass routing and use this model directly.
            strategy: Override the default routing strategy.
            profile: Override auto-detected query profile.
            fallback_models: Restrict candidates to these models.
            session_id: For cost tracking.
            user_id: For cost tracking.

        Yields:
            Text chunks from the selected model.

        Raises:
            ValueError: If an unknown strategy is specified.
            AllProvidersExhaustedError: If all models in the chain fail.
        """
        # Start the proactive health-check loop on first use (H3).
        await self._ensure_health_checks_started()

        # Capability pre-flight: reject images / reasoning_effort / thinking
        # for models that can't handle them BEFORE any tokens are spent (the
        # adapter enforces the same guards per call as a second layer).
        images = kwargs.get("images")
        reasoning_effort = kwargs.get("reasoning_effort")
        thinking = kwargs.get("thinking")
        safety_check = bool(kwargs.get("safety_check", False))

        # 1. Direct model bypass (AC-1.18 backward compat)
        #
        # The chosen model always goes first — picking a model must still mean
        # that model. But it is no longer the ONLY candidate: when it fails for
        # a reason another provider could survive, the query continues on a
        # substitute (mesh/substitutes.py) instead of dying. The list was a
        # single element, which is why an outage used to end the query.
        if model_id and not strategy:
            cfg = self.harness.registry.get(model_id)
            reasoning_effort = normalize_reasoning_effort(
                reasoning_effort, getattr(cfg, "provider", None)
            )
            if reasoning_effort is not None:
                kwargs["reasoning_effort"] = reasoning_effort
            self._validate_capability_request(
                cfg, images, reasoning_effort, thinking, safety_check,
            )
            # Ensure profile is detected even in bypass path
            active_profile = profile or self._detect_profile(prompt, **kwargs)
            candidate_ids, reasons = self._failover_candidates(
                model_id, kwargs=kwargs,
            )
            async for chunk in self._execute_with_fallback(
                prompt,
                candidate_ids,
                session_id=session_id,
                user_id=user_id,
                profile=active_profile,
                failover_reasons=reasons,
                **kwargs,
            ):
                yield chunk
            return

        profile, decision = await self._select_route(
            prompt, profile=profile, strategy=strategy,
            fallback_models=fallback_models, **kwargs,
        )

        # 7. Build ordered model list (selected + alternatives for fallback)
        models_to_try = [decision.selected_model] + decision.alternatives

        # 9. Execute with fallback chain
        async for chunk in self._execute_with_fallback(
            prompt,
            models_to_try,
            session_id=session_id,
            user_id=user_id,
            profile=profile,
            **kwargs,
        ):
            yield chunk

    async def _select_route(
        self,
        prompt: str,
        *,
        profile: Optional[QueryProfile],
        strategy: Optional[str],
        fallback_models: Optional[list[str]],
        **kwargs: Any,
    ) -> tuple[QueryProfile, RoutingDecision]:
        """Steps 2–6 of the routing path, shared by ``query()`` and
        ``route_decision()``: profile detection, strategy resolution,
        capability-filtered candidates, health filter, strategy select,
        and the empty-selection guard. Token-free (heuristic profile
        detection only) and free of health-check side effects.
        """
        # 2. Auto-detect query profile
        if profile is None:
            profile = self._detect_profile(prompt, **kwargs)

        # 3. Determine strategy (env override → config default; the env
        # knob makes strategy switches a no-deploy operation).
        strategy_name = (
            strategy
            or os.environ.get("MESH_DEFAULT_STRATEGY")
            or self.config.default_strategy
        )
        strategy_impl = self._strategies.get(strategy_name)
        if strategy_impl is None:
            raise ValueError(f"Unknown strategy: {strategy_name}")

        # 4. Get candidates (canonical configs only — aliases collapse)
        candidates = list(
            {cfg.model_id: cfg for cfg in self.harness.registry.values()}.values()
        )
        if fallback_models:
            candidates = [m for m in candidates if m.model_id in fallback_models]

        # 4a. Drop candidates whose configured key is an obvious template
        # placeholder ("sk-your-...", "your-zhipu-...") — they can never
        # authenticate, so routing to them guarantees a 401 cascade. Models
        # with NO key configured are kept: the key may still arrive
        # per-request via a BYOK override.
        placeholder_keyed = [m for m in candidates if _cfg_key_is_placeholder(m)]
        if placeholder_keyed:
            logger.info(
                "Skipping models with placeholder API keys: %s",
                ", ".join(m.model_id for m in placeholder_keyed),
            )
            candidates = [m for m in candidates if not _cfg_key_is_placeholder(m)]
            if not candidates:
                raise ValueError(
                    "All candidate models have placeholder API keys. Replace "
                    "the template values in your environment/.env with real "
                    "keys (python app.py doctor lists their status)."
                )

        # 4b. Restrict candidates to models that can satisfy the request's
        # capability requirements (image input / reasoning effort / thinking).
        images = kwargs.get("images")
        reasoning_effort = kwargs.get("reasoning_effort")
        thinking = kwargs.get("thinking")
        safety_check = bool(kwargs.get("safety_check", False))
        if images:
            candidates = [
                m for m in candidates if getattr(m, "supports_vision", False)
            ]
            if not candidates:
                raise ValueError(
                    "Image input requested but no vision-capable models are "
                    "available in the harness registry."
                )
        if reasoning_effort:
            candidates = [
                m for m in candidates
                if getattr(m, "supports_reasoning_effort", False)
            ]
            if not candidates:
                raise ValueError(
                    "reasoning_effort requested but no models supporting it "
                    "are available in the harness registry."
                )
        if thinking is not None:
            candidates = [
                m for m in candidates
                if getattr(m, "supports_thinking_toggle", False)
            ]
            if not candidates:
                raise ValueError(
                    "thinking toggle requested but no models supporting it "
                    "are available in the harness registry."
                )
        if safety_check:
            candidates = [
                m for m in candidates if getattr(m, "supports_safety_check", False)
            ]
            if not candidates:
                raise ValueError(
                    "safety_check requested but no models supporting it "
                    "are available in the harness registry."
                )

        if not candidates:
            raise ValueError(
                "No candidate models available in harness registry. "
                "Register models before querying."
            )

        # 5. Filter out unhealthy models
        healthy_candidates = [
            m for m in candidates
            if self.health_checker.is_healthy(m.model_id)
        ]
        if not healthy_candidates:
            # All unhealthy — try anyway (might be a cold start)
            logger.warning("All models unhealthy, proceeding with full list")
            healthy_candidates = candidates

        # 6. Make routing decision
        decision = await strategy_impl.select(profile, healthy_candidates)
        # 6b. Guard against empty selected_model (parity with the old
        # inline path).
        _models_to_try = [decision.selected_model] + decision.alternatives
        if not _models_to_try or not _models_to_try[0]:
            raise ValueError(
                f"Routing strategy '{strategy_name}' returned empty "
                f"selected_model with no alternatives."
            )
        self._decision_log.append(decision)
        logger.info(
            "Routing decision: model=%s, strategy=%s, reason=%s",
            decision.selected_model, decision.strategy_used, decision.reason,
        )
        return profile, decision

    async def route_decision(
        self,
        prompt: str,
        *,
        strategy: Optional[str] = None,
        fallback_models: Optional[list[str]] = None,
        **kwargs: Any,
    ) -> RoutingDecision:
        """Compute the routing decision WITHOUT executing a query.

        O1 Track A increment 2 (shadow measurement): the exact selection
        the strategy path would make — profile detection, capability
        filtering, health filter, strategy select — with zero token
        spend and no side effects (health checks are not started).
        Raises the same ValueErrors as ``query()`` when no candidate can
        serve the request; callers should catch and fail open.
        """
        _, decision = await self._select_route(
            prompt, profile=None, strategy=strategy,
            fallback_models=fallback_models, **kwargs,
        )
        return decision

    async def query_complete(
        self,
        prompt: str,
        *args: Any,
        **kwargs: Any,
    ) -> QueryResponse:
        """Execute a complete (non-streaming) query.

        Collects all chunks and returns a QueryResponse with full
        metadata including tokens used, cost, and model.

        Returns:
            QueryResponse with message, model_used, tokens, cost_usd.
        """
        chunks: list[str] = []
        start_time = time.time()

        async for chunk in self.query(prompt, *args, **kwargs):
            chunks.append(chunk)

        elapsed = time.time() - start_time
        full_text = "".join(chunks)

        return QueryResponse(
            message=Message(role=MessageRole.ASSISTANT, content=full_text),
            model_used=self._last_successful_model or "",
            cost_usd=self._last_cost,
            tokens={
                "prompt": self._last_usage.get("prompt_tokens", 0),
                "completion": self._last_usage.get("completion_tokens", 0),
                "total": (
                    self._last_usage.get("prompt_tokens", 0)
                    + self._last_usage.get("completion_tokens", 0)
                ),
            },
            elapsed_sec=elapsed,
        )

    # ----------------------------------------------------------
    # Internal Execution
    # ----------------------------------------------------------

    async def _execute_with_fallback(
        self,
        prompt: str,
        models_to_try: list[str],
        *,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        profile: Optional[QueryProfile] = None,
        failover_reasons: Optional[dict[str, str]] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Execute prompt across models with fallback on failure.

        Tries each model in order. On failure, logs the error and tries
        the next model. If all fail, raises AllProvidersExhaustedError.

        AC-1.8:  Provider failure → fallback chain activates
        AC-1.9:  All providers fail → ALL_PROVIDERS_EXHAUSTED
        AC-1.10: Exponential backoff retry within same model

        Two rules here exist because their absence corrupted real output:

        **Nothing is emitted before it is safe to abandon it.** The first
        ``prefix_buffer_chars`` of a response are held back, so a provider that
        dies on connect, on the first token, or on its way to a usable answer
        can be retried (or replaced) without the customer ever seeing the
        aborted attempt. Before this, a mid-stream failure produced
        ``['<partial-from-A>', '<full-answer-from-A-retry>']`` — the truncated
        preamble left on screen with a second answer stapled under it.

        **Once output has been released, the attempt is not retried.** Retrying
        after real output cannot be made invisible, so it is not attempted; the
        failure is raised and the caller decides. Releasing output and retrying
        anyway is the same corruption by another route.

        ``self._last_failover`` records the substitution, if any, for the SSE
        layer — a silent model switch is the outcome a customer forgives least.
        """
        errors: list[str] = []
        max_retries = self.config.max_retries
        base_delay = self.config.retry_delay_ms / 1000.0
        buffer_limit = max(0, int(getattr(self.config, "prefix_buffer_chars",
                                          DEFAULT_PREFIX_BUFFER_CHARS)))
        self._last_failover = None
        original_model = models_to_try[0] if models_to_try else ""
        failover_reason: dict[str, str] = dict(failover_reasons or {})

        for model_index, model_id in enumerate(models_to_try):
            retry_errors: list[str] = []
            for attempt in range(max_retries):
                start = time.time()
                full_text_parts: list[str] = []
                pending: list[str] = []
                pending_len = 0
                released = False
                try:
                    async for chunk in self._raw_query(
                        model_id=model_id,
                        prompt=prompt,
                        **kwargs,
                    ):
                        full_text_parts.append(chunk)
                        if released:
                            yield chunk
                            continue
                        pending.append(chunk)
                        pending_len += len(chunk)
                        if pending_len >= buffer_limit:
                            # Safe to show: past the point where a retry could
                            # still be invisible.
                            for held in pending:
                                yield held
                            pending = []
                            released = True

                    # Success: flush whatever the buffer was still holding.
                    if not released:
                        for held in pending:
                            yield held
                        released = True

                    elapsed_ms = (time.time() - start) * 1000
                    self._latency_tracker.record_latency(model_id, elapsed_ms)
                    self.health_checker.record_success(model_id)

                    # Calculate actual tokens from output
                    full_text = "".join(full_text_parts)
                    completion_tokens = estimate_tokens(full_text)
                    active_profile = profile or self._detect_profile(prompt, **kwargs)
                    prompt_tokens = active_profile.estimated_tokens

                    # Prompt-cache counters observed by the adapter (only
                    # present when the provider reports usage; streaming
                    # estimates above stay as-is either way).
                    adapter = self._get_adapter(model_id)
                    real_usage = getattr(adapter, "last_usage", None) or {}
                    cache_usage = {
                        k: real_usage.get(k, 0) or 0
                        for k in (
                            "cached_tokens",
                            "prompt_cache_hit_tokens",
                            "prompt_cache_miss_tokens",
                        )
                    }

                    # Record cost
                    cfg = self.harness.registry.get(model_id)
                    actual_cost = 0.0
                    if cfg:
                        actual_cost = self.cost_tracker.record_usage(
                            model_id=model_id,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            cost_per_1k_input=cfg.cost_per_1k_input,
                            cost_per_1k_output=cfg.cost_per_1k_output,
                            session_id=session_id,
                            user_id=user_id,
                            **cache_usage,
                        )

                    # Store metadata for query_complete
                    self._last_successful_model = model_id
                    self._last_usage = {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        **cache_usage,
                        **({"safety_tokens": real_usage["safety_tokens"]}
                           if real_usage.get("safety_tokens") else {}),
                    }
                    self._last_cost = actual_cost

                    if model_index > 0:
                        # A substitute served this query. Recorded rather than
                        # whispered: the SSE layer turns it into one visible
                        # line (owner decision D4).
                        self._last_failover = {
                            "from": original_model,
                            "to": model_id,
                            "reason": failover_reason.get(model_id, ""),
                            "errors": errors[-3:],
                        }
                        logger.warning(
                            "failover: %s -> %s served the query", original_model,
                            model_id,
                        )

                    return  # Success — stop iterating

                except Exception as e:
                    error_msg = (
                        f"{model_id} (attempt {attempt + 1}/{max_retries}): "
                        f"{type(e).__name__}: {e}"
                    )
                    retry_errors.append(error_msg)
                    logger.warning(
                        "Model %s failed (attempt %d/%d): %s",
                        model_id, attempt + 1, max_retries, e,
                    )

                    if released:
                        # The customer has already seen output from this
                        # attempt. A retry would staple a second answer under
                        # the first, so it is refused — the caller reports the
                        # failure instead of quietly corrupting the answer.
                        raise

                    retryable, failure = should_failover(e)
                    if not retryable:
                        # Our request is wrong, the credential is wrong, or the
                        # answer was refused. Another provider changes nothing,
                        # and failing over would hide the real cause.
                        raise

                    # Auth/permission failures (401/403) cannot heal by
                    # retrying the same model with the same key — skip the
                    # remaining retries and fall through to the next model.
                    # Quota-shaped 401/403 responses reach this branch; broken
                    # credentials were refused above by should_failover.
                    if _is_non_retryable(e):
                        logger.info(
                            "Model %s: non-retryable error; skipping "
                            "remaining retries",
                            model_id,
                        )
                        break

                    # Retrying the same endpoint is only worth a wait when the
                    # provider is merely busy. A hard-down provider (5xx, no
                    # route, quota spent, model gone) will not be up in half a
                    # second, so re-asking it just makes the customer wait for
                    # the failover that was going to happen anyway.
                    delay = retry_delay_for(failure.kind, attempt, base_delay)
                    if delay is None:
                        logger.info(
                            "%s is %s — moving to the next candidate instead of "
                            "retrying it", model_id, failure.kind,
                        )
                        break
                    if delay > 0 and self.config.exponential_backoff:
                        from model_harness.core import activity

                        if attempt + 1 < max_retries:
                            activity.emit("llm_retry", model=model_id,
                                          reason=failure.kind, next="same_model")
                        logger.debug("Retrying %s in %.1fs (backoff)",
                                     model_id, delay)
                        await asyncio.sleep(delay)

            # All retries exhausted for this model — record and try next.
            errors.extend(retry_errors)
            self.health_checker.record_failure(model_id)
            if model_index + 1 < len(models_to_try):
                from model_harness.core import activity
                next_model = models_to_try[model_index + 1]
                activity.emit(
                    "llm_retry", model=next_model,
                    reason=f"failover from {model_id} ({failure.kind})",
                    failed_model=model_id,
                )

        # All models exhausted
        raise AllProvidersExhaustedError(
            models_tried=models_to_try, errors=errors,
        )

    def _failover_candidates(
        self, model_id: str, *, kwargs: dict,
    ) -> tuple[list[str], dict[str, str]]:
        """``([model_id, *substitutes], {model_id: reason})`` for a pinned query.

        Never raises: failover is a resilience feature, so a problem in
        computing the chain must leave the query exactly as it was before the
        feature existed — one candidate, the model the user chose.
        """
        try:
            from model_harness.mesh import substitutes as subs
            from model_harness.mesh.failover import (
                failover_enabled,
                openrouter_funded,
            )

            ctx = subs.FailoverContext(
                enabled=failover_enabled(),
                openrouter_funded=openrouter_funded(),
                requires_tools=bool(kwargs.get("tools")),
            )
            chain = subs.chain_for(model_id, registry=self.harness.registry,
                                   ctx=ctx)
        except Exception:
            logger.warning("failover chain unavailable for %s", model_id,
                           exc_info=True)
            return [model_id], {}
        candidates = [model_id] + [c.model_id for c in chain]
        reasons = {c.model_id: c.reason for c in chain}
        if chain:
            logger.info("failover chain for %s: %s", model_id,
                        subs.describe(chain))
        return candidates, reasons

    async def _raw_query(
        self,
        model_id: str,
        prompt: str,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Execute a raw query to a single model via adapter.

        Creates (or reuses) an adapter for the model and streams the response.
        """
        adapter = self._get_adapter(model_id)
        async for chunk in adapter.stream_completion(prompt, **kwargs):
            yield chunk

    @staticmethod
    def _validate_capability_request(
        cfg: Any,
        images: Optional[list[str]],
        reasoning_effort: Optional[str],
        thinking: Optional[bool] = None,
        safety_check: bool = False,
    ) -> None:
        """Reject capability mismatches before any tokens are spent.

        Raises:
            ValueError: If images were given for a non-vision model, or a
                reasoning_effort / thinking toggle was given for a model
                that doesn't support it (or doesn't allow that value).
        """
        model_id = getattr(cfg, "model_id", "?")
        if images and not getattr(cfg, "supports_vision", False):
            raise ValueError(
                f"Model '{model_id}' does not support image input"
            )
        if reasoning_effort:
            if not getattr(cfg, "supports_reasoning_effort", False):
                raise ValueError(
                    f"Model '{model_id}' does not support reasoning_effort"
                )
            allowed = getattr(cfg, "reasoning_efforts", None) or []
            if allowed and reasoning_effort not in allowed:
                raise ValueError(
                    f"Invalid reasoning_effort '{reasoning_effort}' for "
                    f"model '{model_id}'. Allowed values: {allowed}"
                )
        if thinking is not None and not getattr(
            cfg, "supports_thinking_toggle", False
        ):
            raise ValueError(
                f"Model '{model_id}' does not support the thinking toggle"
            )
        if safety_check and not getattr(cfg, "supports_safety_check", False):
            raise ValueError(
                f"Model '{model_id}' does not support safety_check"
            )

    def _get_adapter(self, model_id: str) -> OpenAIAdapter:
        """Get or create an adapter for a model.

        While per-user BYOK key overrides are active (signed-in user's own
        provider keys), a FRESH uncached adapter is built so the user's key
        never leaks into the cached client shared with other users.
        """
        from model_harness.core import user_keys

        if user_keys.user_key_overrides_active():
            cfg = self.harness.registry.get(model_id)
            if cfg is None:
                raise ValueError(f"Unknown model: {model_id}")
            return OpenAIAdapter(cfg)
        if model_id not in self._adapters:
            cfg = self.harness.registry.get(model_id)
            if cfg is None:
                raise ValueError(f"Unknown model: {model_id}")
            self._adapters[model_id] = OpenAIAdapter(cfg)
        return self._adapters[model_id]

    # ----------------------------------------------------------
    # Query Profile Detection
    # ----------------------------------------------------------

    # Keywords for tool detection
    _TOOL_KEYWORDS = re.compile(
        r"\b(call|invoke|execute|run|use|trigger|query|fetch|search|lookup)\b"
        r".*\b(api|tool|function|endpoint|service|database|db|table)\b",
        re.IGNORECASE,
    )
    # Simple complexity indicators
    _COMPLEX_KEYWORDS = re.compile(
        r"\b(design|architect|implement|build|create|develop|distribute|"
        r"system|infrastructure|strategy|optimize|refactor|comprehensive)\b",
        re.IGNORECASE,
    )
    _MEDIUM_KEYWORDS = re.compile(
        r"\b(explain|analyze|compare|summarize|write|describe|outline|"
        r"evaluate|review|investigate)\b",
        re.IGNORECASE,
    )

    def _detect_profile(self, prompt: str, **kwargs: Any) -> QueryProfile:
        """Heuristic query profiling.

        AC-1.15: "call the weather API" → requires_tools=True
        AC-1.16: "hello" → simple, "explain quantum computing" → medium,
                 "design a distributed system for..." → complex
        AC-1.17: uses tiktoken (cl100k) when available via estimate_tokens,
        falling back to ~4 chars/token otherwise.
        """
        tokens = estimate_tokens(prompt)

        # Tool detection
        has_tools_kw = bool(self._TOOL_KEYWORDS.search(prompt))
        has_tools_kwarg = bool(kwargs.get("tools"))
        requires_tools = has_tools_kw or has_tools_kwarg

        # Vision detection
        has_images = bool(kwargs.get("images"))

        # Structured output detection
        has_structured = bool(kwargs.get("response_format"))

        # Complexity classification
        complexity = "simple"
        if tokens > 4000 or bool(self._COMPLEX_KEYWORDS.search(prompt)):
            complexity = "complex"
        elif tokens > 1000 or bool(self._MEDIUM_KEYWORDS.search(prompt)):
            complexity = "medium"

        return QueryProfile(
            estimated_tokens=tokens,
            requires_tools=requires_tools,
            requires_vision=has_images,
            requires_structured_output=has_structured,
            complexity=complexity,
        )

    # ----------------------------------------------------------
    # Cleanup
    # ----------------------------------------------------------

    async def close(self) -> None:
        """Clean up all adapters."""
        await self.health_checker.stop()
        for adapter in self._adapters.values():
            await adapter.close()
        self._adapters.clear()
