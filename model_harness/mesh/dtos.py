"""
Data Transfer Objects for Provider Mesh (Phase 1).

These extend the Phase 0 data model with routing-specific types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class CircuitBreakerState(str, Enum):
    """Circuit breaker states."""
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class QueryProfile:
    """Auto-detected characteristics of a query.

    Used by routing strategies to make intelligent decisions.
    """
    estimated_tokens: int = 0
    requires_tools: bool = False
    requires_vision: bool = False
    requires_structured_output: bool = False
    complexity: str = "simple"  # simple | medium | complex
    domain: Optional[str] = None
    user_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "estimated_tokens": self.estimated_tokens,
            "requires_tools": self.requires_tools,
            "requires_vision": self.requires_vision,
            "requires_structured_output": self.requires_structured_output,
            "complexity": self.complexity,
            "domain": self.domain,
            "user_id": self.user_id,
        }


@dataclass
class RoutingDecision:
    """Result of a routing strategy evaluation.

    Contains the selected model, alternatives for fallback, and metadata
    about why the choice was made.
    """
    selected_model: str
    strategy_used: str = ""
    alternatives: list[str] = field(default_factory=list)
    reason: str = ""
    estimated_cost: float = 0.0
    estimated_latency_ms: float = 0.0

    def to_dict(self) -> dict:
        return {
            "selected_model": self.selected_model,
            "strategy_used": self.strategy_used,
            "alternatives": list(self.alternatives),
            "reason": self.reason,
            "estimated_cost": self.estimated_cost,
            "estimated_latency_ms": self.estimated_latency_ms,
        }


@dataclass
class UsageRecord:
    """A single usage record for cost tracking.

    The cache counters default to 0 so records built from usage payloads
    without cache fields behave exactly as before. ``cached_tokens`` is the
    OpenAI/Moonshot shape (``prompt_tokens_details.cached_tokens``);
    ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens`` are the
    DeepSeek shape — alternative spellings of the same hit/miss split.
    """
    model_id: str
    prompt_tokens: int
    completion_tokens: int
    cost: float
    timestamp: datetime = field(default_factory=datetime.now)
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    cached_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost": self.cost,
            "timestamp": self.timestamp.isoformat(),
            "user_id": self.user_id,
            "session_id": self.session_id,
            "cached_tokens": self.cached_tokens,
            "prompt_cache_hit_tokens": self.prompt_cache_hit_tokens,
            "prompt_cache_miss_tokens": self.prompt_cache_miss_tokens,
        }


@dataclass
class MeshConfig:
    """Configuration for the provider mesh.

    Loaded from YAML or constructed programmatically.
    """
    #: O1 Track A (2026-09-09): cost-aware is the new default — the
    #: pilot shadow data showed capability_match routing everything to
    #: the priority-1 flagship (priciest). Env MESH_DEFAULT_STRATEGY
    #: overrides at runtime (no-deploy strategy switches).
    default_strategy: str = "cost_aware"
    # One bounded attempt per model by default; failover tries the next
    # provider instead of holding the customer on the failing endpoint.
    max_retries: int = 1
    retry_delay_ms: int = 500
    exponential_backoff: bool = True
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_recovery_timeout_sec: int = 30
    circuit_breaker_half_open_max_requests: int = 3
    # Proactive health pings are OFF by default. The background loop pings
    # every provider every `health_check_interval_sec`, which burns API
    # quota while idle (~10K calls/day for 7 models at 60s). The circuit
    # breaker still tracks health REACTIVELY from real query traffic
    # (record_success/record_failure fire on every actual request), so
    # health state stays accurate without idle pings. Set True only if you
    # want proactive reachability checks (e.g. for a cold-start scenario).
    enable_proactive_health_checks: bool = False
    health_check_interval_sec: int = 60
    #: Characters of a streaming response held back before anything is shown.
    #: A provider that fails inside this window can be retried or replaced
    #: without the customer seeing the aborted attempt; past it the output is
    #: real and is never duplicated. 0 disables the buffer and restores the old
    #: behaviour, which corrupted answers — see
    #: docs/plan/cross-provider-failover-2026-09-12.md §4.4.
    prefix_buffer_chars: int = 200
    daily_budgets: dict[str, float] = field(default_factory=dict)
    monthly_hard_cap: float = 500.0
    routing_rules: list[dict] = field(default_factory=list)
    ab_test_splits: dict[str, list[dict]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> MeshConfig:
        """Create MeshConfig from a parsed YAML dict."""
        mesh_data = data.get("mesh", data)

        budgets = mesh_data.get("budgets", {}).get("daily_limits", {})
        monthly_cap = mesh_data.get("budgets", {}).get("monthly_hard_cap", 500.0)

        cb = mesh_data.get("circuit_breaker", {})

        strategies_data = mesh_data.get("strategies", {})
        routing_rules = []
        ab_test_splits = {}
        for name, strat in strategies_data.items():
            if strat.get("type") == "capability_match":
                for rule in strat.get("rules", []):
                    routing_rules.append({
                        "name": name,
                        "match": rule.get("match", {}),
                        "route_to": rule.get("route_to", []),
                    })
            elif strat.get("type") == "a_b_test":
                ab_test_splits[name] = strat.get("splits", [])

        fallback = mesh_data.get("fallback", {})

        return cls(
            default_strategy=mesh_data.get("default_strategy", "capability_match"),
            max_retries=fallback.get("max_retries", 1),
            retry_delay_ms=fallback.get("retry_delay_ms", 500),
            exponential_backoff=fallback.get("exponential_backoff", True),
            circuit_breaker_failure_threshold=cb.get("failure_threshold", 5),
            circuit_breaker_recovery_timeout_sec=cb.get("recovery_timeout_sec", 30),
            circuit_breaker_half_open_max_requests=cb.get("half_open_max_requests", 3),
            enable_proactive_health_checks=mesh_data.get(
                "enable_proactive_health_checks", False
            ),
            health_check_interval_sec=mesh_data.get("health_check_interval_sec", 60),
            daily_budgets=budgets,
            monthly_hard_cap=monthly_cap,
            routing_rules=routing_rules,
            ab_test_splits=ab_test_splits,
        )

    def to_dict(self) -> dict:
        return {
            "default_strategy": self.default_strategy,
            "max_retries": self.max_retries,
            "retry_delay_ms": self.retry_delay_ms,
            "exponential_backoff": self.exponential_backoff,
            "circuit_breaker_failure_threshold": self.circuit_breaker_failure_threshold,
            "circuit_breaker_recovery_timeout_sec": self.circuit_breaker_recovery_timeout_sec,
            "circuit_breaker_half_open_max_requests": self.circuit_breaker_half_open_max_requests,
            "health_check_interval_sec": self.health_check_interval_sec,
            "daily_budgets": dict(self.daily_budgets),
            "monthly_hard_cap": self.monthly_hard_cap,
            "routing_rules": list(self.routing_rules),
            "ab_test_splits": dict(self.ab_test_splits),
        }
