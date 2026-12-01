"""Cross-provider failover: the substitute chain for a model.

Why this module exists: the mesh has a fallback chain, a circuit breaker and
cost-aware ordering, and none of it helps when a *specific* model's provider
falls over — because "fall back" there means "pick a different model by price",
which silently changes the product the user chose. This module answers a
different question:

    given this model, what else can serve the SAME job, in what order?

The answer is **committed data, not inference** (``config/model_substitutes.json``).
Deriving "kimi-k3 is also moonshotai/kimi-k3" from string similarity is exactly
how a failover lands on a model that cannot call tools, and the agent path has
no way to recover from that. Each entry carries ``verified_at`` and a
``probed_agentic`` flag; an entry that is missing or unprobed yields **no**
failover rather than a guess.

Owner decisions this encodes (2026-09-12):

* Same model via OpenRouter comes FIRST — but only when the customer has their
  own OpenRouter BYOK key *with a balance* (``ctx.openrouter_funded``). A key
  that exists but cannot pay would fail over into a second failure.
* BYOK only: we never hold an OpenRouter key, so a request without one gets the
  cross-vendor chain and nothing else.
* Chain length is capped; a candidate more expensive than
  ``max_cost_multiplier`` is dropped instead of quietly spending the customer's
  remaining budget.

Pure module: no network, no I/O at import time, no globals that change. The
registry is passed in so this is trivially testable.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

#: The committed mapping table, beside the other pinned config data.
TABLE_FILE = Path(__file__).resolve().parents[2] / "config" / "model_substitutes.json"

#: Chain length cap: how many substitutes we are willing to try. Two keeps the
#: worst-case latency and spend bounded while still surviving a single-provider
#: outage plus one bad substitute.
DEFAULT_CHAIN_LIMIT = 2

#: Refuse a substitute whose blended cost exceeds this multiple of the
#: original's. A failover must not turn a cheap query into an expensive one.
DEFAULT_MAX_COST_MULTIPLIER = 1.5

#: Blended-cost weights, matching CostAwareStrategy so "similar cost" means the
#: same thing everywhere in the mesh.
_BLEND_IN = 0.7
_BLEND_OUT = 0.3

#: Cost-band edges in $/1M blended. A second line of defence behind the
#: per-chain multiplier: a "sibling" that is an order of magnitude away is a
#: different product even if some multiplier happens to allow it.
BAND_EDGES = (0.10, 0.50, 2.00)

#: Substitute kinds, in the order they are preferred.
KIND_SAME_MODEL_OPENROUTER = "same-model-openrouter"
KIND_SAME_VENDOR = "same-vendor"
KIND_SIBLING_VENDOR = "sibling-vendor"


@dataclass(frozen=True)
class Substitute:
    """One failover candidate: a *registered* model id we can actually call."""

    model_id: str
    kind: str
    reason: str
    cost_multiplier: float

    def as_event(self, *, from_model: str) -> dict:
        """The payload for the SSE ``failover`` event / run record."""
        return {
            "from": from_model,
            "to": self.model_id,
            "kind": self.kind,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class FailoverContext:
    """What the resolver needs to know about THIS request.

    Deliberately a plain value object: no request globals, so the chain can be
    computed and asserted in a unit test without a Flask or agent context.
    """

    enabled: bool = False
    #: True only when the request has an OpenRouter key AND it can pay. See
    #: ``model_harness.web.byok_balance`` for how that is established.
    openrouter_funded: bool = False
    requires_tools: bool = False
    chain_limit: int = DEFAULT_CHAIN_LIMIT
    max_cost_multiplier: float = DEFAULT_MAX_COST_MULTIPLIER
    #: Capability predicates the substitute must satisfy, by model id. Kept as
    #: a callable so this module never imports the registry types.
    eligible: Optional[Any] = None


def blended_cost(cfg: Any) -> float:
    """Blended $/1M for a ``ProviderConfig`` (config costs are per 1k)."""
    return 1000.0 * (
        _BLEND_IN * float(getattr(cfg, "cost_per_1k_input", 0.0) or 0.0)
        + _BLEND_OUT * float(getattr(cfg, "cost_per_1k_output", 0.0) or 0.0)
    )


def band_of(cost: float) -> int:
    """Cheap/medium/premium/expensive index for a blended $/1M cost."""
    for index, edge in enumerate(BAND_EDGES):
        if cost < edge:
            return index
    return len(BAND_EDGES)


def _class_compatible(base_cost: float, base_band: int, candidate_cost: float) -> bool:
    """Whether a cross-vendor candidate is "similar performance and cost".

    Adjacent bands count as the same class. Exact band equality was too strict
    for the case that matters most: our declared rates for the cheapest models
    straddle a band edge (``deepseek-flash`` blends to $0.57 = band 2 while
    ``glm-5.3-flash`` blends to $0.26 = band 1), so a budget model's chain
    refused the cheaper budget substitute beside it — the cross-vendor half of
    the feature silently did nothing for exactly the tier most likely to need
    it.

    Also: a candidate that is CHEAPER than the model it replaces is always
    compatible, whatever the bands say. Refusing to fail over to something
    cheaper protects nothing the cost gate is for.
    """
    if candidate_cost <= base_cost:
        return True
    return abs(band_of(candidate_cost) - base_band) <= 1


# ── The table ────────────────────────────────────────────────────────

_CACHE: dict | None = None


def table() -> dict:
    """The committed mapping table (``{}`` when unreadable — never raises).

    A missing or corrupt table means **no failover**, which is the safe
    direction: the query behaves exactly as it did before this feature existed.
    """
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        data = json.loads(TABLE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("substitute table unreadable (%s) — failover disabled", exc)
        data = {}
    _CACHE = data if isinstance(data, dict) else {}
    return _CACHE


def reset_cache() -> None:
    """Drop the loaded table (tests, and an operator editing the file live)."""
    global _CACHE
    _CACHE = None


def entry_for(model_id: str) -> dict:
    """The table entry for a model id ({} when absent)."""
    models = table().get("models") or {}
    entry = models.get(model_id)
    return entry if isinstance(entry, dict) else {}


def openrouter_ids() -> list[str]:
    """Every OpenRouter id named by the table, for targeted registration."""
    out: list[str] = []
    for entry in ((table().get("models") or {}) if table() else {}).values():
        if not isinstance(entry, dict):
            continue
        or_id = (entry.get("openrouter") or {}).get("id")
        if or_id and or_id not in out:
            out.append(str(or_id))
    return out


# ── Resolution ───────────────────────────────────────────────────────

def _registered(registry: Any, model_id: str) -> Any:
    if registry is None or not model_id:
        return None
    try:
        return registry.get(model_id)
    except Exception:  # pragma: no cover - registry is a dict in practice
        return None


def _eligible(cfg: Any, ctx: FailoverContext) -> bool:
    """Capability parity: the substitute must accept what we are about to send.

    A tool-using agent must not fail over to a model with no tool support
    (``mesh/strategies.filter_capable`` already makes this point for routing);
    when the caller supplies a richer predicate, it wins.
    """
    if cfg is None:
        return False
    if ctx.eligible is not None:
        try:
            return bool(ctx.eligible(cfg))
        except Exception:  # pragma: no cover - defensive
            return False
    if ctx.requires_tools and not getattr(cfg, "supports_tools", False):
        return False
    return True


def _reason(kind: str, source: dict, original: Any, candidate: Any) -> str:
    label = (source.get("label") or "").strip()
    if kind == KIND_SAME_MODEL_OPENROUTER:
        return (f"the same model ({label or candidate.model_id}) served by "
                "OpenRouter")
    if kind == KIND_SAME_VENDOR:
        return f"another endpoint of the same vendor ({label or candidate.model_id})"
    return (f"a same-class model from another provider "
            f"({label or candidate.model_id})")


def chain_for(
    model_id: str,
    *,
    registry: Any,
    ctx: FailoverContext,
) -> list[Substitute]:
    """Ordered failover candidates for ``model_id``. Empty means "no failover".

    Order (owner decision D1/D2a): same model on OpenRouter **first**, and only
    when the customer's own key is funded; then another endpoint of the same
    vendor; then a same-class sibling vendor.

    Never raises: any problem yields a shorter chain, not an exception on the
    path that exists to survive a provider failure.
    """
    if not ctx.enabled or not model_id:
        return []

    original = _registered(registry, model_id)
    if original is None:
        return []
    base_cost = blended_cost(original)
    base_band = band_of(base_cost)

    entry = entry_for(model_id)
    if not entry:
        return []

    candidates: list[Substitute] = []

    # 1. Same model, via OpenRouter — requires a FUNDED BYOK key.
    or_entry = entry.get("openrouter") or {}
    or_id = str(or_entry.get("id") or "")
    if or_id and ctx.openrouter_funded and or_entry.get("probed_agentic"):
        cfg = _registered(registry, or_id)
        if _eligible(cfg, ctx):
            candidates.append(Substitute(
                model_id=or_id,
                kind=KIND_SAME_MODEL_OPENROUTER,
                reason=_reason(KIND_SAME_MODEL_OPENROUTER, or_entry, original, cfg),
                cost_multiplier=_multiplier(base_cost, cfg),
            ))

    # 2/3. Same-vendor alternative, then sibling vendors — both from the table,
    # in the owner's declared order (the table is the priority).
    for item in (entry.get("siblings") or []):
        if not isinstance(item, dict):
            continue
        sib_id = str(item.get("id") or "")
        if not sib_id or sib_id == model_id:
            continue
        cfg = _registered(registry, sib_id)
        if not _eligible(cfg, ctx):
            continue
        if not item.get("probed_agentic"):
            # Unprobed substitutes are not offered for agent runs. This is the
            # same evidence bar as the OpenRouter curated set.
            continue
        sib_cost = blended_cost(cfg)
        kind = (KIND_SAME_VENDOR
                if getattr(cfg, "provider", None) == getattr(original, "provider", None)
                else KIND_SIBLING_VENDOR)
        if kind == KIND_SIBLING_VENDOR and not _class_compatible(
                base_cost, base_band, sib_cost):
            # A different class of product — skip rather than substitute.
            continue
        candidates.append(Substitute(
            model_id=sib_id,
            kind=kind,
            reason=_reason(kind, item, original, cfg),
            cost_multiplier=_multiplier(base_cost, cfg),
        ))

    # Cost gate + chain cap, applied after ordering so the cost check can never
    # promote a candidate (order is a policy decision, the gate only removes).
    kept = [c for c in candidates if c.cost_multiplier <= ctx.max_cost_multiplier]
    dropped = len(candidates) - len(kept)
    if dropped:
        logger.info("failover: dropped %d candidate(s) over %.2fx cost for %s",
                    dropped, ctx.max_cost_multiplier, model_id)

    seen: set[str] = set()
    out: list[Substitute] = []
    for cand in kept:
        if cand.model_id in seen:
            continue
        seen.add(cand.model_id)
        out.append(cand)
        if len(out) >= max(0, int(ctx.chain_limit)):
            break
    return out


def _multiplier(base_cost: float, cfg: Any) -> float:
    """Candidate cost as a multiple of the original (1.0 when base is free)."""
    if base_cost <= 0:
        return 1.0
    return round(blended_cost(cfg) / base_cost, 4)


def describe(chain: Iterable[Substitute]) -> str:
    """One human line for a log or a run record."""
    items = list(chain)
    if not items:
        return "no failover candidates"
    return "; ".join(f"{c.model_id} ({c.kind}, {c.cost_multiplier:.2f}x)"
                     for c in items)
