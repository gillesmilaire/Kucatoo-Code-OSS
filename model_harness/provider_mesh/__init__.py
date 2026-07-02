"""
H1: Provider Mesh — Multi-provider routing, fallback, load balancing, cost tracking.

Routes each query to the best AI provider based on configurable strategies.
Supports automatic fallback when providers fail.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from typing import AsyncIterator, Optional

from openai import AsyncOpenAI

from model_harness.core.interfaces import (
    IProviderMesh,
    ModelConfig,
    QueryRequest,
    QueryResponse,
    Message,
    MessageRole,
)

logger = logging.getLogger(__name__)


class RoutingStrategy:
    """Enumeration of available routing strategies."""
    FIRST_AVAILABLE = "first_available"
    LEAST_COST = "least_cost"
    LEAST_LATENCY = "least_latency"
    ROUND_ROBIN = "round_robin"
    WEIGHTED = "weighted"
    CAPABILITY_MATCH = "capability_match"


class ProviderMesh(IProviderMesh):
    """
    Intelligent multi-provider routing layer (H1).

    Manages a fleet of AI model providers, selecting the optimal
    provider for each query based on cost, latency, capability,
    and availability.

    Features:
        - 6 routing strategies
        - Automatic fallback on failure
        - Cost estimation and tracking
        - Latency-aware selection
        - Round-robin load distribution
        - Health checking
    """

    def __init__(
        self,
        models: list[ModelConfig] | None = None,
        default_strategy: str = RoutingStrategy.LEAST_COST,
        fallback_order: list[str] | None = None,
        latency_window_sec: float = 300.0,
    ):
        """
        Initialize the provider mesh.

        Args:
            models: Initial set of model configurations
            default_strategy: Default routing strategy
            fallback_order: Ordered model IDs for fallback (first → last)
            latency_window_sec: Window for latency calculations
        """
        self._models: dict[str, ModelConfig] = {}
        self._clients: dict[str, AsyncOpenAI] = {}
        self._default_strategy = default_strategy
        self._fallback_order = fallback_order or []
        self._latency_window_sec = latency_window_sec

        # Latency tracking: model_id → [(timestamp, latency_ms), ...]
        self._latency_history: dict[str, list[tuple[float, float]]] = defaultdict(list)

        # Round-robin counter
        self._rr_counter: int = 0

        # Cost tracking
        self._total_cost_usd: float = 0.0
        self._query_count: int = 0

        # Register initial models
        if models:
            for model in models:
                self.register_model(model)

    # ─── Model Management ───────────────────────────────────────

    def register_model(self, config: ModelConfig) -> None:
        """Register a new model/provider in the mesh."""
        api_key = os.getenv(config.api_key_env)
        if not api_key:
            logger.warning(
                "No API key found for %s (env: %s). Model registered but may fail.",
                config.model_id, config.api_key_env,
            )

        self._models[config.model_id] = config
        self._clients[config.model_id] = AsyncOpenAI(
            api_key=api_key or "missing-key",
            base_url=config.api_base,
        )
        logger.info(
            "Registered model: %s | provider=%s | $%.4f/1k in | $%.4f/1k out",
            config.model_id, config.provider,
            config.cost_per_1k_input, config.cost_per_1k_output,
        )

    def remove_model(self, model_id: str) -> None:
        """Remove a model from the mesh."""
        self._models.pop(model_id, None)
        self._clients.pop(model_id, None)
        self._latency_history.pop(model_id, None)
        logger.info("Removed model: %s", model_id)

    def get_available_models(self) -> list[ModelConfig]:
        """List all registered models with status."""
        return list(self._models.values())

    # ─── Routing ────────────────────────────────────────────────

    async def query(
        self, request: QueryRequest, stream: bool = False
    ) -> QueryResponse | AsyncIterator[str]:
        """
        Route a query to the best provider and return the response.

        If the primary provider fails, automatically falls back
        through the fallback chain.
        """
        candidates = list(self._models.values())
        if not candidates:
            raise RuntimeError("No models registered in the provider mesh")

        # Override model selection if explicitly specified
        if request.model_id and request.model_id in self._models:
            selected = self._models[request.model_id]
        else:
            selected = self._select_model(request, candidates)

        if stream:
            return self._stream_query(selected, request)

        return await self._execute_query(selected, request)

    def _select_model(
        self, request: QueryRequest, candidates: list[ModelConfig]
    ) -> ModelConfig:
        """Select the best model for this query using the configured strategy."""
        strategy = getattr(request.metadata, "routing_strategy", None) or self._default_strategy

        if strategy == RoutingStrategy.LEAST_COST:
            return self._select_least_cost(candidates)
        elif strategy == RoutingStrategy.LEAST_LATENCY:
            return self._select_least_latency(candidates)
        elif strategy == RoutingStrategy.ROUND_ROBIN:
            return self._select_round_robin(candidates)
        elif strategy == RoutingStrategy.WEIGHTED:
            return self._select_weighted(candidates)
        elif strategy == RoutingStrategy.CAPABILITY_MATCH:
            return self._select_capability_match(request, candidates)
        else:  # FIRST_AVAILABLE
            return candidates[0]

    def _select_least_cost(self, candidates: list[ModelConfig]) -> ModelConfig:
        """Select the cheapest model capable of handling the query."""
        return min(
            candidates,
            key=lambda m: m.cost_per_1k_input + m.cost_per_1k_output,
        )

    def _select_least_latency(self, candidates: list[ModelConfig]) -> ModelConfig:
        """Select the model with the best recent median latency."""
        now = time.time()
        cutoff = now - self._latency_window_sec

        scored = []
        for model in candidates:
            # Get recent latencies within window
            recent = [
                lat for ts, lat in self._latency_history.get(model.model_id, [])
                if ts > cutoff
            ]
            if recent:
                p50 = sorted(recent)[len(recent) // 2]
            else:
                p50 = 1000.0  # Default: assume 1 second
            scored.append((p50, model))

        scored.sort(key=lambda x: x[0])
        return scored[0][1]

    def _select_round_robin(self, candidates: list[ModelConfig]) -> ModelConfig:
        """Distribute queries evenly across candidates."""
        idx = self._rr_counter % len(candidates)
        self._rr_counter += 1
        return candidates[idx]

    def _select_weighted(self, candidates: list[ModelConfig]) -> ModelConfig:
        """Weighted random selection based on priority (lower = more traffic)."""
        import random
        weights = [1.0 / max(m.priority, 1) for m in candidates]
        total = sum(weights)
        normalized = [w / total for w in weights]
        return random.choices(candidates, weights=normalized, k=1)[0]

    def _select_capability_match(
        self, request: QueryRequest, candidates: list[ModelConfig]
    ) -> ModelConfig:
        """Select the model that best matches the query's capability needs."""
        needs_tools = request.tools is not None and len(request.tools) > 0
        capable = [
            m for m in candidates
            if (not needs_tools or m.supports_tools)
        ]
        if not capable:
            capable = candidates  # Fallback to any
        return self._select_least_cost(capable)

    # ─── Query Execution ────────────────────────────────────────

    async def _execute_query(
        self, model: ModelConfig, request: QueryRequest
    ) -> QueryResponse:
        """Execute a query against a specific model with fallback support."""
        start_time = time.time()

        # Build fallback chain: selected model first, then fallback order
        fallback_chain = [model.model_id]
        for fid in self._fallback_order:
            if fid not in fallback_chain and fid in self._models:
                fallback_chain.append(fid)

        last_error = None
        for model_id in fallback_chain:
            cfg = self._models[model_id]
            client = self._clients[model_id]
            try:
                response = await self._call_model(cfg, client, request)
                latency_ms = (time.time() - start_time) * 1000

                # Track latency
                self._latency_history[model_id].append((time.time(), latency_ms))
                # Prune old entries
                if len(self._latency_history[model_id]) > 1000:
                    self._latency_history[model_id] = (
                        self._latency_history[model_id][-500:]
                    )

                # Track cost
                cost = self._estimate_cost(cfg, response)
                self._total_cost_usd += cost
                self._query_count += 1

                response.latency_ms = latency_ms
                response.cost_usd = cost
                response.model_used = model_id
                return response

            except Exception as e:
                logger.warning(
                    "Model %s failed: %s. Trying next in fallback chain...",
                    model_id, e,
                )
                last_error = e
                continue

        raise RuntimeError(
            f"All models in fallback chain failed. Last error: {last_error}"
        )

    async def _call_model(
        self,
        config: ModelConfig,
        client: AsyncOpenAI,
        request: QueryRequest,
    ) -> QueryResponse:
        """Make the actual API call to the model provider."""
        # Convert our Message objects to OpenAI format
        openai_messages = [
            {
                "role": msg.role.value,
                "content": msg.content,
                **({"tool_call_id": msg.tool_call_id} if msg.tool_call_id else {}),
                **({"tool_calls": msg.tool_calls} if msg.tool_calls else {}),
            }
            for msg in request.messages
        ]

        kwargs = {
            "model": config.model_id,
            "messages": openai_messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }

        if request.tools:
            kwargs["tools"] = request.tools

        completion = await client.chat.completions.create(**kwargs)
        choice = completion.choices[0]
        msg = choice.message

        # Build response
        response_content = msg.content or ""
        tool_calls_made = 0

        if msg.tool_calls:
            tool_calls_made = len(msg.tool_calls)
            tool_calls_data = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in msg.tool_calls
            ]

            return QueryResponse(
                message=Message(
                    role=MessageRole.ASSISTANT,
                    content=response_content,
                    tool_calls=tool_calls_data,
                ),
                model_used=config.model_id,
                tool_calls_made=tool_calls_made,
                tokens_used=completion.usage.total_tokens if completion.usage else 0,
            )

        return QueryResponse(
            message=Message(role=MessageRole.ASSISTANT, content=response_content),
            model_used=config.model_id,
            tool_calls_made=0,
            tokens_used=completion.usage.total_tokens if completion.usage else 0,
        )

    async def _stream_query(
        self, model: ModelConfig, request: QueryRequest
    ) -> AsyncIterator[str]:
        """Stream a query response token by token."""
        openai_messages = [
            {
                "role": msg.role.value,
                "content": msg.content,
            }
            for msg in request.messages
        ]

        client = self._clients[model.model_id]
        kwargs = {
            "model": model.model_id,
            "messages": openai_messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "stream": True,
        }

        if request.tools:
            kwargs["tools"] = request.tools

        stream = await client.chat.completions.create(**kwargs)
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    # ─── Health & Monitoring ────────────────────────────────────

    async def health_check(self, model_id: str) -> bool:
        """Quick health check for a specific model."""
        if model_id not in self._clients:
            return False
        try:
            client = self._clients[model_id]
            await client.models.list()
            return True
        except Exception:
            return False

    async def health_check_all(self) -> dict[str, bool]:
        """Health check all registered models."""
        results = {}
        for model_id in self._models:
            results[model_id] = await self.health_check(model_id)
        return results

    def _estimate_cost(self, config: ModelConfig, response: QueryResponse) -> float:
        """Estimate the USD cost of a response."""
        # Approximate: assume output tokens are ~1/3 of total
        total = response.tokens_used
        input_tokens = max(total // 3, 1)  # Rough estimate
        output_tokens = total - input_tokens
        input_cost = (input_tokens / 1000) * config.cost_per_1k_input
        output_cost = (output_tokens / 1000) * config.cost_per_1k_output
        return input_cost + output_cost

    # ─── Statistics ─────────────────────────────────────────────

    @property
    def stats(self) -> dict:
        """Get mesh-wide statistics."""
        return {
            "models_registered": len(self._models),
            "total_queries": self._query_count,
            "total_cost_usd": round(self._total_cost_usd, 6),
            "avg_cost_per_query": round(
                self._total_cost_usd / max(self._query_count, 1), 6
            ),
            "strategy": self._default_strategy,
        }

    def model_latency_stats(self, model_id: str) -> dict:
        """Get latency statistics for a specific model."""
        now = time.time()
        cutoff = now - self._latency_window_sec
        recent = [
            lat for ts, lat in self._latency_history.get(model_id, [])
            if ts > cutoff
        ]
        if not recent:
            return {"model_id": model_id, "samples": 0}

        sorted_lat = sorted(recent)
        return {
            "model_id": model_id,
            "samples": len(recent),
            "p50_ms": sorted_lat[len(sorted_lat) // 2],
            "p95_ms": sorted_lat[int(len(sorted_lat) * 0.95)],
            "p99_ms": sorted_lat[int(len(sorted_lat) * 0.99)],
            "min_ms": sorted_lat[0],
            "max_ms": sorted_lat[-1],
        }
