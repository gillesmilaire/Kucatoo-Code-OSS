"""
Routing Strategies for Provider Mesh (Phase 1).

Each strategy implements the RouterStrategy protocol.
They select a model from candidates based on different criteria.

AC coverage:
  AC-1.1: FIRST_AVAILABLE
  AC-1.2: LEAST_COST
  AC-1.3: LEAST_LATENCY
  AC-1.4: ROUND_ROBIN
  AC-1.5: WEIGHTED
  AC-1.6: A_B_TEST
  AC-1.7: CAPABILITY_MATCH
"""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Any, Optional, Protocol

from model_harness.mesh.dtos import QueryProfile, RoutingDecision


# Forward type reference — avoids circular import
ModelConfig = Any  # model_harness.core.config.ProviderConfig


class RouterStrategy(Protocol):
    """Interface for a routing strategy."""

    async def select(
        self,
        profile: QueryProfile,
        candidates: list[ModelConfig],
    ) -> RoutingDecision:
        """Select a model from candidates for the given query profile."""
        ...


def filter_capable(
    models: list[ModelConfig], profile: QueryProfile
) -> list[ModelConfig]:
    """Filter candidates by capability requirements.

    Returns only models that satisfy all requirements in the profile.
    """
    result = []
    for m in models:
        if profile.requires_tools and not m.supports_tools:
            continue
        if profile.requires_vision and not m.supports_vision:
            continue
        if profile.requires_structured_output and not m.capabilities.supports_structured_output:
            continue
        if m.max_context_window < profile.estimated_tokens:
            continue
        result.append(m)
    return result


def estimate_cost(profile: QueryProfile, model: ModelConfig) -> float:
    """Estimate cost for a query on a given model."""
    input_cost = (profile.estimated_tokens / 1000) * model.cost_per_1k_input
    output_tokens = profile.estimated_tokens // 2
    output_cost = (output_tokens / 1000) * model.cost_per_1k_output
    return round(input_cost + output_cost, 6)


# ================================================================
# Strategy Implementations
# ================================================================

class FirstAvailableStrategy:
    """Try primary model; fall through chain on failure.

    Honours priority ordering (lower = preferred).
    AC-1.1
    """

    def __init__(self):
        self._last_index: dict[str, int] = {}

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="first_available",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            capable = list(candidates)

        # Sort by priority
        capable.sort(key=lambda m: m.priority)
        first = capable[0]
        alternatives = [m.model_id for m in capable[1:]]

        return RoutingDecision(
            selected_model=first.model_id,
            strategy_used="first_available",
            alternatives=alternatives,
            reason=f"Priority order: {' → '.join([first.model_id] + alternatives)}",
        )


class RoundRobinStrategy:
    """Distribute requests evenly across providers.

    AC-1.4: each provider receives ~equal requests (±15%).
    """

    def __init__(self):
        self._counter: int = 0

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="round_robin",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            capable = list(candidates)

        selected = capable[self._counter % len(capable)]
        self._counter += 1

        alternatives = [m.model_id for m in capable if m.model_id != selected.model_id]

        return RoutingDecision(
            selected_model=selected.model_id,
            strategy_used="round_robin",
            alternatives=alternatives,
            reason=f"Round-robin index {self._counter} mod {len(capable)}",
        )


class LeastCostStrategy:
    """Route to the cheapest model that can handle the query.

    AC-1.2
    """

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="least_cost",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used="least_cost",
                reason="No capable model found; using default",
            )

        # Sort by total cost per token
        capable.sort(
            key=lambda m: m.cost_per_1k_input + m.cost_per_1k_output
        )
        best = capable[0]

        return RoutingDecision(
            selected_model=best.model_id,
            strategy_used="least_cost",
            alternatives=[m.model_id for m in capable[1:]],
            reason=(
                f"Cheapest capable model: "
                f"${best.cost_per_1k_input:.4f}/1k in, "
                f"${best.cost_per_1k_output:.4f}/1k out"
            ),
            estimated_cost=estimate_cost(profile, best),
        )


class CostAwareStrategy:
    """Cost-aware default routing (O1 Track A, 2026-09-09).

    The pilot's Gate A data showed capability_match routing everything
    to the priority-1 flagship (k3 — the priciest model). This strategy
    is the fix: complexity-tiered, cost-first routing.

    - simple / medium profiles → cheapest capable model (flash-class
      economics; the owner's "cost as ceiling" reframe).
    - complex profiles → the capable model with the largest context
      window, tie-broken by cost (flagships for big tasks only).
    - alternatives → remaining capable models, cheapest first (the
      fallback chain buys cost even on failures).
    """

    def __init__(self, blend_in: float = 0.7, blend_out: float = 0.3):
        self.blend_in = blend_in
        self.blend_out = blend_out

    def _blended(self, model: ModelConfig) -> float:
        return (
            self.blend_in * model.cost_per_1k_input
            + self.blend_out * model.cost_per_1k_output
        )

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="cost_aware",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used="cost_aware",
                reason="No capable model found; using default",
            )

        if profile.complexity == "complex":
            best = max(
                capable,
                key=lambda m: (m.max_context_window, -self._blended(m)),
            )
            reason = (
                f"Cost-aware: complex → largest context "
                f"({best.max_context_window // 1000}k), "
                f"${self._blended(best):.4f} blended/1k"
            )
        else:
            best = min(capable, key=self._blended)
            reason = (
                f"Cost-aware: {profile.complexity} → cheapest capable, "
                f"${self._blended(best):.4f} blended/1k"
            )

        alternatives = [
            m.model_id
            for m in sorted(
                (m for m in capable if m.model_id != best.model_id),
                key=self._blended,
            )
        ]
        return RoutingDecision(
            selected_model=best.model_id,
            strategy_used="cost_aware",
            alternatives=alternatives,
            reason=reason,
            estimated_cost=estimate_cost(profile, best),
        )


class LeastLatencyStrategy:
    """Route to the model with best recent P50 latency.

    AC-1.3
    """

    def __init__(self, window_size: int = 100):
        self.window_size = window_size
        self._latency_history: dict[str, list[float]] = defaultdict(list)

    def record_latency(self, model_id: str, latency_ms: float) -> None:
        """Record a latency observation for a model."""
        history = self._latency_history[model_id]
        history.append(latency_ms)
        if len(history) > self.window_size:
            self._latency_history[model_id] = history[-self.window_size:]

    def _get_p50(self, model_id: str) -> float:
        """Return P50 (median) latency or default 1000ms."""
        hist = self._latency_history.get(model_id, [])
        if not hist:
            return 1000.0
        return sorted(hist)[len(hist) // 2]

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="least_latency",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used="least_latency",
                reason="No capable model; using default",
            )

        scored = []
        for model in capable:
            p50 = self._get_p50(model.model_id)
            scored.append((p50, model))

        scored.sort(key=lambda x: x[0])
        best = scored[0][1]
        best_p50 = scored[0][0]

        return RoutingDecision(
            selected_model=best.model_id,
            strategy_used="least_latency",
            alternatives=[m[1].model_id for m in scored[1:]],
            reason=f"Lowest P50 latency: {best_p50:.0f}ms",
            estimated_latency_ms=best_p50,
        )


class CapabilityMatchStrategy:
    """Route based on query complexity and capability requirements.

    AC-1.7: query requiring tools routes only to models with
    supports_tools=True; query with 128K tokens excludes models
    with max_context < 128K.
    """

    def __init__(self, routing_rules: Optional[list[dict]] = None):
        self.routing_rules = routing_rules or []

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="capability_match",
                reason="No candidates available",
            )

        # First filter by hard capability requirements
        capable = filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used="capability_match",
                reason="No capable model found; using default",
            )

        # Then apply routing rules if available
        if self.routing_rules:
            for rule in self.routing_rules:
                match = rule.get("match", {})
                if self._matches(profile, match):
                    route_to = rule.get("route_to", [])
                    available = {m.model_id: m for m in capable}
                    for target in route_to:
                        if target in available:
                            alts = [
                                mid for mid in route_to if mid != target and mid in available
                            ]
                            alts += [
                                m.model_id for m in capable if m.model_id not in route_to
                            ]
                            return RoutingDecision(
                                selected_model=target,
                                strategy_used="capability_match",
                                alternatives=alts,
                                reason=f"Rule match: {match}",
                            )

        # Default: prefer by priority
        capable.sort(key=lambda m: m.priority)
        first = capable[0]

        return RoutingDecision(
            selected_model=first.model_id,
            strategy_used="capability_match",
            alternatives=[m.model_id for m in capable[1:]],
            reason=f"Capability match, priority {first.priority}",
        )

    def _matches(self, profile: QueryProfile, match: dict) -> bool:
        """Check if a profile matches a routing rule."""
        for key, value in match.items():
            attr = getattr(profile, key, None)
            if attr != value:
                return False
        return True


class WeightedStrategy:
    """Weighted random distribution across providers.

    AC-1.5: with weights [A:70, B:20, C:10], distribution
    across 1000 requests matches weights within ±5%.
    """

    def __init__(self, weights: Optional[dict[str, float]] = None):
        self.weights = weights or {}

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="weighted",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            capable = list(candidates)

        # Build weight list
        model_weights = []
        for m in capable:
            w = self.weights.get(m.model_id, 1.0)
            model_weights.append((m, w))

        total_weight = sum(w for _, w in model_weights)
        if total_weight <= 0:
            total_weight = len(model_weights)
            model_weights = [(m, 1.0) for m, _ in model_weights]

        r = random.uniform(0, total_weight)
        cumulative = 0.0
        selected = model_weights[0][0]
        for model, weight in model_weights:
            cumulative += weight
            if r <= cumulative:
                selected = model
                break

        alternatives = [m.model_id for m in capable if m.model_id != selected.model_id]

        return RoutingDecision(
            selected_model=selected.model_id,
            strategy_used="weighted",
            alternatives=alternatives,
            reason=f"Weighted random (weights: {self.weights})",
        )


class ABTestStrategy:
    """Split traffic for A/B testing between model variants.

    AC-1.6: across 1000 requests, split is 50/50 ±3%.
    """

    def __init__(self, splits: Optional[list[dict]] = None):
        """Initialize with a list of {"model": "...", "weight": 0.5} dicts."""
        self.splits = splits or []

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        if not candidates:
            return RoutingDecision(
                selected_model="",
                strategy_used="a_b_test",
                reason="No candidates available",
            )

        capable = filter_capable(candidates, profile)
        if not capable:
            capable = list(candidates)

        available = {m.model_id: m for m in capable}

        if self.splits:
            total_weight = sum(s.get("weight", 0.5) for s in self.splits)
            if total_weight <= 0:
                total_weight = len(self.splits)

            r = random.uniform(0, total_weight)
            cumulative = 0.0
            selected_id = self.splits[0].get("model", capable[0].model_id)
            for split in self.splits:
                cumulative += split.get("weight", 0.5)
                if r <= cumulative:
                    selected_id = split.get("model", "")
                    break

            if selected_id in available:
                selected = available[selected_id]
            else:
                selected = capable[0]
        else:
            # Equal split
            selected = random.choice(capable)

        alternatives = [m.model_id for m in capable if m.model_id != selected.model_id]

        return RoutingDecision(
            selected_model=selected.model_id,
            strategy_used="a_b_test",
            alternatives=alternatives,
            reason=f"A/B test split: {self.splits}",
        )
