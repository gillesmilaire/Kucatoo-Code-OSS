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
    IProviderMesh,
    QueryResponse,
    RoutingStrategy,
    Message,
    MessageRole,
)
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

    def _register_default_strategies(self) -> None:
        """Register all built-in routing strategies."""
        self._strategies[RoutingStrategy.FIRST_AVAILABLE.value] = FirstAvailableStrategy()
        self._strategies[RoutingStrategy.ROUND_ROBIN.value] = RoundRobinStrategy()
        self._strategies[RoutingStrategy.LEAST_COST.value] = LeastCostStrategy()
        self._strategies[RoutingStrategy.LEAST_LATENCY.value] = self._latency_tracker
        self._strategies[RoutingStrategy.CAPABILITY_MATCH.value] = CapabilityMatchStrategy(
            routing_rules=self.config.routing_rules
        )
        # Track which model actually succeeded (for query_complete metadata)
        self._last_successful_model: Optional[str] = None

        self._strategies[RoutingStrategy.WEIGHTED.value] = WeightedStrategy()
        self._strategies[RoutingStrategy.A_B_TEST.value] = ABTestStrategy()

    def register_strategy(self, name: str, strategy: Any) -> None:
        """Register a custom routing strategy.

        Args:
            name: Strategy name (must match a RoutingStrategy enum value).
            strategy: Object implementing the RouterStrategy protocol.
        """
        self._strategies[name] = strategy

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
        """
        # 1. Direct model bypass (AC-1.18 backward compat)
        if model_id and not strategy:
            async for chunk in self._execute_with_fallback(
                prompt,
                [model_id],
                session_id=session_id,
                user_id=user_id,
                profile=profile,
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

        # 8. Execute with fallback chain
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

        Collects all chunks and returns a QueryResponse.
        """
        chunks: list[str] = []
        model_used = ""
        start_time = time.time()

        async def _collect() -> None:
            nonlocal model_used
            async for event in self.query(prompt, *args, **kwargs):
                if isinstance(event, tuple) and len(event) == 2 and event[0] == "_meta":
                    model_used = event[1]
                else:
                    chunks.append(event)

        await _collect()

        elapsed = time.time() - start_time
        full_text = "".join(chunks)

        return QueryResponse(
            message=Message(role=MessageRole.ASSISTANT, content=full_text),
            model_used=model_used,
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
        """
        errors: list[str] = []
        for model_id in models_to_try:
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

                # Record cost
                cfg = self.harness.registry.get(model_id)
                active_profile = profile or QueryProfile()
                if cfg:
                    self.cost_tracker.record_usage(
                        model_id=model_id,
                        prompt_tokens=active_profile.estimated_tokens,
                        completion_tokens=active_profile.estimated_tokens // 2,
                        cost_per_1k_input=cfg.cost_per_1k_input,
                        cost_per_1k_output=cfg.cost_per_1k_output,
                        session_id=session_id,
                        user_id=user_id,
                    )

                # Emit metadata for query_complete
                yield ("_meta", model_id)
                return  # Success

            except Exception as e:
                error_msg = f"{model_id}: {type(e).__name__}: {e}"
                errors.append(error_msg)
                logger.warning("Model %s failed: %s", model_id, e)
                self.health_checker.record_failure(model_id)
                continue

        raise AllProvidersExhaustedError(
            models_tried=models_to_try, errors=errors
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

    def _get_adapter(self, model_id: str) -> OpenAIAdapter:
        """Get or create an adapter for a model."""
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
        AC-1.17: token estimate within ±30% of tiktoken ground truth
        """
        # Token estimation: ~4 chars per token
        tokens = max(1, len(prompt) // 4)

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
