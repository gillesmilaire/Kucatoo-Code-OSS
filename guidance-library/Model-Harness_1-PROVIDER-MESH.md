# Model Harness — Phase 1: Provider Mesh & Routing

| Model | Input $/1K | Output $/1K | 500-token query | 2000-token query |
|-------|-----------|------------|----------------|----------------|
| kimi-k2.7-code | $0.001 | $0.002 | $0.00075 | $0.003 |
| kimi-k2.7-highspeed | $0.0005 | $0.001 | $0.000375 | $0.0015 |
| glm-5.2-code | $0.003 | $0.008 | $0.00275 | $0.011 |
> **Status**: Draft v1.0  
> **Estimated Effort**: 2–3 sprints (4–6 weeks)  
> **Depends on**: Phase 0 (Foundation & Architecture)
| deepseek-v4-pro | $0.004 | $0.012 | $0.004 | $0.016 |
| deepseek-v4-flash | $0.002 | $0.006 | $0.002 | $0.008 |
---

## 1. Executive Summary
      type: "capability_match"
### 1.1 Problem Statement

- **Intelligent routing**: Choose the best model for each query based on cost, capability, and latency
- **Fallback chains**: If a provider is down, automatically route to a backup
- **Cost management**: Route simple queries to cheaper models, complex ones to powerful models
        - match: { complexity: "simple" }
          route_to: ["kimi-k2.7-highspeed"]  # Fast & cheap for simple queries
        - match: { complexity: "simple", requires_tools: false }
          route_to: ["deepseek-v4-flash"]  # Low-cost for simple non-tool queries
- **Load balancing**: Distribute requests across providers to respect rate limits
- **A/B testing**: Compare model outputs for the same input

### 1.2 Vision

A **Provider Mesh** — an intelligent routing layer that sits between the harness and the adapters, making decisions about where to send each request based on configurable policies.

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Successful automatic fallback | > 99% | Inject simulated failures |
| Cost reduction vs. single-model baseline | 30–50% | Cost per query tracking |
| P50 latency improvement | 2× faster | Route simple queries to fast models |
| Provider utilization balance | < 20% stddev across providers | Rate limit headroom |

---

      "kimi-k2.7-code": 5.00     # $5/day
      "kimi-k2.7-highspeed": 3.00 # $3/day
```
┌───────────────────────────────────────────────┐
│               ModelHarness (Phase 0)            │
│  query() → calls →                             │
├───────────────────────────────────────────────┤
│           Phase 1: Provider Mesh               │
│  ┌─────────────────────────────────────────┐  │
│  │         Router Engine                    │  │
│  │  ┌─────────┐ ┌──────────┐ ┌──────────┐ │  │
│  │  │ Strategy │ │ Fallback │ │ Cost     │ │  │
│  │  │ Picker   │ │ Chain    │ │ Tracker  │ │  │
│  │  └─────────┘ └──────────┘ └──────────┘ │  │
│  └─────────────────────────────────────────┘  │
│  ┌─────────┐ ┌─────────┐ ┌─────────┐        │  │
│  │ Adapter  │ │ Adapter  │ │ Adapter  │  ...   │  │
│  │ (Kimi)   │ │ (GLM)   │ │ (DS)    │        │  │
│  └─────────┘ └─────────┘ └─────────┘        │  │
├───────────────────────────────────────────────┤
│            Provider APIs (external)            │
└───────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 Router Engine

#### 3.1.1 Core Interface

```python
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Protocol

class RoutingStrategy(str, Enum):
    FIRST_AVAILABLE = "first_available"     # Try providers in order
    LEAST_LATENCY = "least_latency"         # Pick fastest recent performer
    LEAST_COST = "least_cost"              # Pick cheapest capable provider
    CAPABILITY_MATCH = "capability_match"  # Pick best match for query needs
    ROUND_ROBIN = "round_robin"            # Distribute evenly
    WEIGHTED = "weighted"                  # Weighted random distribution
    A_B_TEST = "a_b_test"                  # Split traffic for comparison

@dataclass
class RoutingDecision:
    selected_model: str
    strategy_used: RoutingStrategy
    alternatives: list[str] = field(default_factory=list)
    reason: str = ""
    estimated_cost: float = 0.0
    estimated_latency_ms: float = 0.0

@dataclass
class QueryProfile:
    """Auto-detected characteristics of a query."""
    estimated_tokens: int = 0
    requires_tools: bool = False
    requires_vision: bool = False
    requires_structured_output: bool = False
    complexity: str = "simple"  # simple | medium | complex
    domain: Optional[str] = None
    user_id: Optional[str] = None

class RouterStrategy(Protocol):
    """Interface for a routing strategy."""
    async def select(
        self,
        profile: QueryProfile,
        candidates: list[ModelConfig],
    ) -> RoutingDecision: ...
```

#### 3.1.2 Strategy Implementations

```python
import random
import time
from collections import defaultdict

class LeastCostStrategy:
    """Route to the cheapest model that can handle the query."""

    def __init__(self, cost_tracker: "CostTracker"):
        self.cost_tracker = cost_tracker

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        # Filter by capability requirements
        capable = self._filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used=RoutingStrategy.LEAST_COST,
                reason="No capable model found; using default",
            )

        # Sort by cost per token
        capable.sort(key=lambda m: m.cost_per_1k_input + m.cost_per_1k_output)
        best = capable[0]

        return RoutingDecision(
            selected_model=best.model_id,
            strategy_used=RoutingStrategy.LEAST_COST,
            alternatives=[m.model_id for m in capable[1:]],
            reason=f"Cheapest capable model: ${best.cost_per_1k_input:.4f}/1k in",
            estimated_cost=self._estimate_cost(profile, best),
        )

    def _filter_capable(
        self, models: list[ModelConfig], profile: QueryProfile
    ) -> list[ModelConfig]:
        return [
            m for m in models
            if (not profile.requires_tools or m.capabilities.supports_tools)
            and (not profile.requires_vision or m.capabilities.supports_vision)
            and (not profile.requires_structured_output or m.capabilities.supports_structured_output)
            and m.capabilities.max_context_window >= profile.estimated_tokens
        ]

    def _estimate_cost(self, profile: QueryProfile, model: ModelConfig) -> float:
        input_cost = (profile.estimated_tokens / 1000) * model.cost_per_1k_input
        output_cost = (profile.estimated_tokens // 2 / 1000) * model.cost_per_1k_output
        return input_cost + output_cost


class LeastLatencyStrategy:
    """Route to the model with best recent P50/P95 latency."""

    def __init__(self, window_minutes: int = 5):
        self.window_minutes = window_minutes
        self._latency_history: dict[str, list[float]] = defaultdict(list)

    def record_latency(self, model_id: str, latency_ms: float):
        now = time.time()
        self._latency_history[model_id].append(latency_ms)
        # Prune old entries
        self._latency_history[model_id] = (
            self._latency_history[model_id][-100:]
        )

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        capable = self._filter_capable(candidates, profile)
        if not capable:
            return RoutingDecision(
                selected_model=candidates[0].model_id,
                strategy_used=RoutingStrategy.LEAST_LATENCY,
                reason="No capable model; using default",
            )

        # Score by median latency
        scored = []
        for model in capable:
            hist = self._latency_history.get(model.model_id, [])
            p50 = sorted(hist)[len(hist) // 2] if hist else 1000.0
            scored.append((p50, model))

        scored.sort(key=lambda x: x[0])
        best = scored[0][1]

        return RoutingDecision(
            selected_model=best.model_id,
            strategy_used=RoutingStrategy.LEAST_LATENCY,
            alternatives=[m[1].model_id for m in scored[1:]],
            reason=f"Lowest P50 latency: {scored[0][0]:.0f}ms",
            estimated_latency_ms=scored[0][0],
        )


class FallbackChainStrategy:
    """Try primary model; fall through chain on failure."""

    def __init__(self, chain: list[str]):
        self.chain = chain  # Ordered list of model_ids

    async def select(
        self, profile: QueryProfile, candidates: list[ModelConfig]
    ) -> RoutingDecision:
        available = {m.model_id: m for m in candidates}
        first = None
        alternatives = []

        for model_id in self.chain:
            if model_id in available:
                if first is None:
                    first = available[model_id]
                else:
                    alternatives.append(model_id)

        if not first:
            first = candidates[0]

        return RoutingDecision(
            selected_model=first.model_id,
            strategy_used=RoutingStrategy.FIRST_AVAILABLE,
            alternatives=alternatives,
            reason=f"Fallback chain: {' → '.join([first.model_id] + alternatives)}",
        )
```

### 3.2 Provider Mesh Core

```python
class ProviderMesh:
    """Intelligent routing layer wrapping multiple adapters."""

    def __init__(self, harness: "ModelHarness"):
        self.harness = harness
        self.strategies: dict[str, RouterStrategy] = {}
        self._default_strategy = RoutingStrategy.LEAST_COST
        self._cost_tracker = CostTracker()
        self._latency_tracker = LeastLatencyStrategy()

        # Register default strategies
        self.register_strategy(RoutingStrategy.LEAST_COST, LeastCostStrategy(self._cost_tracker))
        self.register_strategy(RoutingStrategy.LEAST_LATENCY, self._latency_tracker)

    def register_strategy(self, name: str, strategy: RouterStrategy):
        self.strategies[name] = strategy

    async def query(
        self,
        prompt: str,
        strategy: Optional[RoutingStrategy] = None,
        profile: Optional[QueryProfile] = None,
        fallback_models: Optional[list[str]] = None,
        **kwargs,
    ):
        """Route query through the mesh with automatic decision-making."""

        # 1. Auto-detect query profile if not provided
        profile = profile or self._detect_profile(prompt, **kwargs)

        # 2. Determine strategy
        strategy = strategy or self._default_strategy
        strategy_impl = self.strategies.get(strategy)
        if not strategy_impl:
            raise ValueError(f"Unknown strategy: {strategy}")

        # 3. Get candidates
        candidates = list(self.harness.registry.values())
        if fallback_models:
            candidates = [m for m in candidates if m.model_id in fallback_models]

        # 4. Make routing decision
        decision = await strategy_impl.select(profile, candidates)

        # 5. Execute with fallback
        last_error = None
        models_to_try = [decision.selected_model] + decision.alternatives

        for model_id in models_to_try:
            try:
                start = time.time()
                async for chunk in self.harness.query(
                    prompt, model_id=model_id, **kwargs
                ):
                    yield chunk

                elapsed = time.time() - start
                self._latency_tracker.record_latency(model_id, elapsed * 1000)
                self._cost_tracker.record_usage(
                    model_id=model_id,
                    prompt_tokens=...,
                    completion_tokens=...,
                )
                return  # Success — stop iterating fallbacks

            except Exception as e:
                last_error = e
                continue  # Try next fallback

        # All fallbacks exhausted
        raise RuntimeError(
            f"All {len(models_to_try)} models failed. Last error: {last_error}"
        )

    def _detect_profile(self, prompt: str, **kwargs) -> QueryProfile:
        """Heuristic query profiling."""
        tokens = len(prompt) // 4
        has_tools = bool(kwargs.get("tools"))
        has_images = bool(kwargs.get("images"))

        complexity = "simple"
        if tokens > 4000:
            complexity = "complex"
        elif tokens > 1000:
            complexity = "medium"

        return QueryProfile(
            estimated_tokens=tokens,
            requires_tools=has_tools,
            requires_vision=has_images,
            complexity=complexity,
        )
```

### 3.3 Cost Tracker & Budget Management

```python
from dataclasses import dataclass, field
from datetime import datetime, timedelta

@dataclass
class UsageRecord:
    model_id: str
    prompt_tokens: int
    completion_tokens: int
    cost: float
    timestamp: datetime = field(default_factory=datetime.now)

class CostTracker:
    """Track per-model, per-user, and aggregate costs."""

    def __init__(self):
        self._records: list[UsageRecord] = []
        self._budgets: dict[str, float] = {}  # model_id → daily budget

    def record_usage(
        self, model_id: str, prompt_tokens: int, completion_tokens: int
    ) -> float:
        config = MODELS_CONFIG.get(model_id, {})
        input_cost = (prompt_tokens / 1000) * config.get("cost_per_1k_input", 0)
        output_cost = (completion_tokens / 1000) * config.get("cost_per_1k_output", 0)
        total_cost = input_cost + output_cost

        self._records.append(UsageRecord(
            model_id=model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=total_cost,
        ))
        return total_cost

    def daily_cost(self, model_id: Optional[str] = None) -> float:
        today = datetime.now().date()
        relevant = [
            r for r in self._records
            if r.timestamp.date() == today
            and (model_id is None or r.model_id == model_id)
        ]
        return sum(r.cost for r in relevant)

    def within_budget(self, model_id: str) -> bool:
        budget = self._budgets.get(model_id, float("inf"))
        return self.daily_cost(model_id) < budget

    def set_budget(self, model_id: str, daily_limit: float):
        self._budgets[model_id] = daily_limit
```

### 3.4 Health Check & Circuit Breaker

```python
import asyncio
from datetime import datetime, timedelta

class CircuitBreakerState(Enum):
    CLOSED = "closed"        # Normal operation
    OPEN = "open"            # Failing — reject requests
    HALF_OPEN = "half_open"  # Testing if recovered

@dataclass
class CircuitBreaker:
    model_id: str
    failure_threshold: int = 5
    recovery_timeout_sec: int = 30
    failure_count: int = 0
    state: CircuitBreakerState = CircuitBreakerState.CLOSED
    last_failure: Optional[datetime] = None

    def record_success(self):
        if self.state == CircuitBreakerState.HALF_OPEN:
            self.state = CircuitBreakerState.CLOSED
            self.failure_count = 0

    def record_failure(self):
        self.failure_count += 1
        self.last_failure = datetime.now()
        if self.failure_count >= self.failure_threshold:
            self.state = CircuitBreakerState.OPEN

    def allow_request(self) -> bool:
        if self.state == CircuitBreakerState.CLOSED:
            return True
        if self.state == CircuitBreakerState.OPEN:
            if (datetime.now() - self.last_failure).seconds >= self.recovery_timeout_sec:
                self.state = CircuitBreakerState.HALF_OPEN
                return True
            return False
        # HALF_OPEN — allow one test request
        return True


class HealthChecker:
    """Proactive health checks for all providers."""

    def __init__(self, mesh: ProviderMesh, interval_sec: int = 60):
        self.mesh = mesh
        self.interval_sec = interval_sec
        self.circuit_breakers: dict[str, CircuitBreaker] = {}
        self._running = False

    async def start(self):
        self._running = True
        while self._running:
            for model_id in self.mesh.harness.registry:
                await self._ping(model_id)
            await asyncio.sleep(self.interval_sec)

    async def stop(self):
        self._running = False

    async def _ping(self, model_id: str):
        """Send a minimal ping to verify provider is responsive."""
        try:
            async for _ in self.mesh.harness.query(
                "Respond with only the word 'ok'.",
                model_id=model_id,
                max_tokens=5,
            ):
                pass
            self._record_health(model_id, True)
        except Exception:
            self._record_health(model_id, False)

    def _record_health(self, model_id: str, success: bool):
        if model_id not in self.circuit_breakers:
            self.circuit_breakers[model_id] = CircuitBreaker(model_id=model_id)
        cb = self.circuit_breakers[model_id]
        if success:
            cb.record_success()
        else:
            cb.record_failure()

    def is_healthy(self, model_id: str) -> bool:
        cb = self.circuit_breakers.get(model_id)
        if cb is None:
            return True
        return cb.allow_request()
```

---

## 4. Routing Policy Configuration

### 4.1 YAML Schema

```yaml
# mesh-config.yaml
mesh:
  default_strategy: "least_cost"
  
  strategies:
    # Production traffic routing
    production:
      type: "least_cost"
      rules:
          route_to: ["kimi-k2.7-code"]  # Fast & cheap
          route_to: ["kimi-k2.7-code"]  # Fast & cheap
        - match: { complexity: "medium", requires_tools: true }
          route_to: ["deepseek-v4-pro", "GLM-5.2"]  # Tool-capable
        - match: { complexity: "complex" }
          route_to: ["GLM-5.2", "deepseek-v4-pro"]  # Most capable
    
    # A/B testing config
    ab_test_coding:
      type: "a_b_test"
      splits:
        - model: "deepseek-v4-pro"
          weight: 0.5
        - model: "GLM-5.2"
          weight: 0.5
      evaluation_metric: "code_correctness"

  fallback:
    max_retries: 3
    retry_delay_ms: 500
    exponential_backoff: true
    
  circuit_breaker:
    failure_threshold: 5
    recovery_timeout_sec: 30
    half_open_max_requests: 3

  budgets:
    daily_limits:
      "deepseek-v4-pro": 10.00   # $10/day
      "kimi-k2.7-code": 5.00          # $5/day
      "kimi-k2.7-code": 5.00          # $5/day
    monthly_hard_cap: 500.00     # $500/month aggregate
```

---

## 5. Implementation Plan

### Sprint 1: Routing Core (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Define `RouterStrategy` protocol | TL | 3 | Interface spec |
| Implement `LeastCostStrategy` | Dev | 6 | Cost-based router |
| Implement `LeastLatencyStrategy` | Dev | 6 | Latency-based router |
| Implement `FallbackChainStrategy` | Dev | 4 | Ordered fallback |
| Build `QueryProfile` detector | Dev | 5 | Heuristic profiler |
| Unit tests for all strategies | Dev | 6 | Test suite |

### Sprint 2: Provider Mesh (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Implement `ProviderMesh` orchestrator | Dev | 8 | Main mesh class |
| Connect mesh to `ModelHarness` | Dev | 4 | Integration |
| `CostTracker` with daily budgets | Dev | 5 | Cost management |
| `HealthChecker` + `CircuitBreaker` | Dev | 6 | Resilience |
| Mesh config YAML loader | Dev | 3 | Configuration |

### Sprint 3: Observability & Stress Test (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Routing decision logging | Dev | 3 | Structured log events |
| Prometheus metrics export | Dev | 5 | Latency/cost/fallback metrics |
| Chaos monkey: inject provider failures | Dev | 4 | Resilience validation |
| A/B test framework | TL | 6 | Traffic splitting |
| Performance benchmark report | Dev | 4 | P50/P95/P99 latency |

---

## 6. Cost Modeling

### 6.1 Estimated Per-Query Costs

| Model | Input $/1K | Output $/1K | 500-token query | 2000-token query |
| Kimi k2.7 Code | $0.001 | $0.002 | $0.00075 | $0.003 |
| Kimi k2.7 Code | $0.001 | $0.002 | $0.00075 | $0.003 |
| GLM 5.2 | $0.003 | $0.008 | $0.00275 | $0.011 |
| MiniMax M3 | $0.002 | $0.005 | $0.00175 | $0.007 |
| Qwen 3.7 Max | $0.002 | $0.006 | $0.002 | $0.008 |
| DeepSeek V4 Pro | $0.004 | $0.012 | $0.004 | $0.016 |

### 6.2 Savings Projection

With intelligent routing (route 60% simple → Kimi, 30% medium → DeepSeek, 10% complex → GLM):

| Scenario | Daily Cost (10K queries) | Savings vs. GLM-only |
|----------|------------------------|---------------------|
| GLM-only (baseline) | $27.50 | — |
| DeepSeek-only | $40.00 | -45% (worse!) |
| **Mesh: LeastCost** | **$12.30** | **55% savings** |
| Mesh: LeastLatency | $15.80 | 43% savings |

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| Cost tracking underestimates actual spend | Medium | High | Add buffer (10%) to all estimates; compare with provider billing weekly |
| Latency strategy ping-pongs between providers | Low | Medium | Add dampening factor (min switch interval 60s) |
| Circuit breaker false positives | Medium | Medium | Half-open state with graceful degradation |
| Query profile misclassification | Medium | Medium | Log all decisions; allow manual override per user/domain |

---

## 8. Integration with Phases 0 & 2+

### 8.1 Phase 0 Interface Changes

The `ModelHarness.query()` method gains an optional `mesh_options` parameter:

```python
async def query(
    self,
    prompt: str,
    model_id: Optional[str] = None,
    mesh_options: Optional[dict] = None,  # NEW
    ...
) -> AsyncIterator[ModelResponse]:
    if mesh_options:
        # Use provider mesh for routing
        mesh = ProviderMesh(self)
        async for chunk in mesh.query(prompt, **mesh_options):
            yield chunk
    else:
        # Direct model query (Phase 0 behavior, backward compatible)
        ...
```

### 8.2 Data Feed for Phase 2 (Tools)

The mesh will record which models are used for tool-calling queries, feeding into Phase 2's tool capability mapping.

---

## 11. Acceptance Criteria

### Routing Strategy Correctness
- [ ] **AC-1.1**: `FIRST_AVAILABLE` strategy: given providers [A(healthy), B(healthy)], query routes to A; given [A(down), B(healthy)], query routes to B within 500ms of detecting A's failure
- [ ] **AC-1.2**: `LEAST_COST` strategy: given models at $0.001, $0.005, and $0.010 per 1K tokens, query routes to $0.001 model when all are capability-compatible
- [ ] **AC-1.3**: `LEAST_LATENCY` strategy: after 100 queries where model A averages 200ms and model B averages 800ms, next query routes to model A with p95 confidence
- [ ] **AC-1.4**: `ROUND_ROBIN` strategy: across 1000 requests to 4 providers, each receives 250 ± 15% requests (stddev < 15%)
- [ ] **AC-1.5**: `WEIGHTED` strategy: with weights [A:70, B:20, C:10], distribution across 1000 requests matches weights within ±5%
- [ ] **AC-1.6**: `A_B_TEST` strategy: across 1000 requests, split is 50/50 ± 3% between two model variants
- [ ] **AC-1.7**: `CAPABILITY_MATCH` strategy: query requiring tools routes only to models with `supports_tools=True`; query with 128K estimated tokens excludes models with max_context < 128K

### Fallback & Resilience
- [ ] **AC-1.8**: Provider returns HTTP 503 → fallback chain activates, next provider selected within configurable timeout (default 5s)
- [ ] **AC-1.9**: All 3 providers in chain fail → error returned with code `ALL_PROVIDERS_EXHAUSTED` and per-provider failure reasons
- [ ] **AC-1.10**: Retry with exponential backoff: provider timeout → retry at 1s, 2s, 4s, then fallback (configurable max_retries=3)
- [ ] **AC-1.11**: Circuit breaker: after 5 consecutive failures to provider A, it is marked unhealthy for 30s;在此期间 requests skip to next healthy provider

### Cost Tracking
- [ ] **AC-1.12**: CostTracker records input/output tokens per query with ±5% accuracy vs. actual API billing
- [ ] **AC-1.13**: Cost per query is logged at DEBUG level with model_id, token counts, and calculated cost
- [ ] **AC-1.14**: Cumulative session cost is queryable: `mesh.get_session_cost(session_id)` returns total within 10ms

### Query Profiling
- [ ] **AC-1.15**: `QueryProfile` auto-detection: query with `"call the weather API"` → `requires_tools=True`
- [ ] **AC-1.16**: `QueryProfile` complexity classification: "hello" → simple, "explain quantum computing" → medium, "design a distributed system for..." → complex
- [ ] **AC-1.17**: Estimated token count is within ±30% of actual token usage (measured against tiktoken ground truth)

### Backward Compatibility
- [ ] **AC-1.18**: Phase 0 `harness.query(prompt, model_id="glm-5.2")` still works without mesh_options — direct routing preserved
- [ ] **AC-1.19**: Existing `Model-API.md` V1.09 provider configurations load correctly into `ModelConfig` objects

### Performance
- [ ] **AC-1.20**: Routing decision overhead < 5ms (measured from `router.select()` entry to return)
- [ ] **AC-1.21**: ProviderMesh.query() adds ≤ 10ms overhead vs. direct provider call (excluding network latency)

### Integration Handoff
- [ ] **AC-1.22**: `RoutingDecision` object contains all fields Phase 2 needs to log tool-calling model selection
- [ ] **AC-1.23**: Provider health status is queryable via `mesh.health()` returning `{"provider_id": "healthy"|"degraded"|"down"}`

---

*End of Phase 1 PRD. Next: Phase 2 — Tool System & Function Calling.*
