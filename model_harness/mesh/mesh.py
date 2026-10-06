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
from model_harness.mesh.adapter import OpenAIAdapter
from model_harness.mesh.cost_tracker import CostTracker
from model_harness.mesh.dtos import MeshConfig, QueryProfile, RoutingDecision
from model_harness.mesh.health import HealthChecker
from model_harness.mesh.strategies import (
    ABTestStrategy,
    CapabilityMatchStrategy,
    FirstAvailableStrategy,
    LeastCostStrategy,
    LeastLatencyStrategy,
    RoundRobinStrategy,
    WeightedStrategy,
)

logger = logging.getLogger(__name__)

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
        """Return list of available model configs from the harness registry."""
        return list(self.harness.registry.values())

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

        # 1. Direct model bypass (AC-1.18 backward compat)
        if model_id and not strategy:
            self._validate_capability_request(
                self.harness.registry.get(model_id),
                images, reasoning_effort, thinking,
            )
            # Ensure profile is detected even in bypass path
            active_profile = profile or self._detect_profile(prompt, **kwargs)
            async for chunk in self._execute_with_fallback(
                prompt,
                [model_id],
                session_id=session_id,
                user_id=user_id,
                profile=active_profile,
                **kwargs,
            ):
                yield chunk
            return

        # 2. Auto-detect query profile
        if profile is None:
            profile = self._detect_profile(prompt, **kwargs)

        # 3. Determine strategy
        strategy_name = strategy or self.config.default_strategy
        strategy_impl = self._strategies.get(strategy_name)
        if strategy_impl is None:
            raise ValueError(f"Unknown strategy: {strategy_name}")

        # 4. Get candidates
        candidates = list(self.harness.registry.values())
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
        # capability requirements (image input / reasoning effort).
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
        self._decision_log.append(decision)
        logger.info(
            "Routing decision: model=%s, strategy=%s, reason=%s",
            decision.selected_model, decision.strategy_used, decision.reason,
        )

        # 7. Build ordered model list (selected + alternatives for fallback)
        models_to_try = [decision.selected_model] + decision.alternatives

        # 8. Guard against empty selected_model
        if not models_to_try or not models_to_try[0]:
            raise ValueError(
                f"Routing strategy '{strategy_name}' returned empty "
                f"selected_model with no alternatives."
            )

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
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Execute prompt across models with fallback on failure.

        Tries each model in order. On failure, logs the error and tries
        the next model. If all fail, raises AllProvidersExhaustedError.

        AC-1.8:  Provider failure → fallback chain activates
        AC-1.9:  All providers fail → ALL_PROVIDERS_EXHAUSTED
        AC-1.10: Exponential backoff retry within same model
        """
        errors: list[str] = []
        max_retries = self.config.max_retries
        base_delay = self.config.retry_delay_ms / 1000.0

        for model_id in models_to_try:
            retry_errors: list[str] = []
            for attempt in range(max_retries):
                try:
                    start = time.time()
                    full_text_parts: list[str] = []

                    async for chunk in self._raw_query(
                        model_id=model_id,
                        prompt=prompt,
                        **kwargs,
                    ):
                        full_text_parts.append(chunk)
                        yield chunk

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
                    }
                    self._last_cost = actual_cost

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

                    # Auth/permission failures (401/403) cannot heal by
                    # retrying the same model with the same key — skip the
                    # remaining retries and fall through to the next model.
                    if _is_non_retryable(e):
                        logger.info(
                            "Model %s: non-retryable error; skipping "
                            "remaining retries",
                            model_id,
                        )
                        break

                    # Exponential backoff before retry (AC-1.10)
                    if attempt < max_retries - 1:
                        delay = base_delay * (2 ** attempt)
                        if self.config.exponential_backoff:
                            logger.debug(
                                "Retrying %s in %.1fs (backoff)",
                                model_id, delay,
                            )
                            await asyncio.sleep(delay)

            # All retries exhausted for this model — record and try next
            errors.extend(retry_errors)
            self.health_checker.record_failure(model_id)

        # All models exhausted
        raise AllProvidersExhaustedError(
            models_tried=models_to_try, errors=errors,
        )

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
