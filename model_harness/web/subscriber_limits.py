"""Subscriber shared-model caps (hosting plan §2 guard, pricing locked
2026-08-16).

Paid customers drive their tier's shared DeepSeek models on the
operator's key within a **dollar-denominated monthly budget** — never a
token budget. That is the grandfathered-price back-door: if provider
rates rise, the customer's price stays grandfathered but the token count
declines, while the operator's exposure (the dollar cap) never moves.
Caps are priced at sticker rates; cache hits and off-peak discounts are
margin upside. Everything is env-tunable so the operator can dial
budgets without a deploy.

Customer-facing unit = **credits** (1 credit = $0.01 of included model
usage). The ledger and the gate run on dollars; credits are a stable
display abstraction — a Flash run and a Pro run simply debit different
credit counts, and the credit's meaning never changes when the provider
reprices.

Tier → shared models (hosting_tiers.TIER_DEFAULTS):
    micro  = none (BYOK only)                    (cap default $0 → 0 credits)
    basic  = deepseek-v4-flash                   (cap default $6 → 600 credits)
    plus   = flash + deepseek-v4-pro             (cap default $10 → 1,000)
    pro    = flash + deepseek-v4-pro             (cap default $15 → 1,500)

A user's OWN provider key always bypasses the gate (BYOK runs on their
quota — wired in the query path already).
"""

from __future__ import annotations

import os

from model_harness.web import clients as clients_store
from model_harness.web import hosting_tiers

#: 1 credit = this many dollars of included model usage.
_CREDIT_USD = 0.01

#: Fallback budgets when the tier's env var is unset (dollars of COGS).
_DEFAULT_CAPS = {
    "micro": 0.0,
    "basic": 6.0,
    "plus": 10.0,
    "pro": 15.0,
}

#: Monthly egress allowance per bandwidth add-on tier (GB). Small is
#: included in every plan; medium/large are paid add-ons. Env-tunable via
#: SUBSCRIBER_BANDWIDTH_<TIER>_GB so the operator can dial without a deploy.
_DEFAULT_BANDWIDTH_GB = {"small": 10, "medium": 100, "large": 1000}
_GB = 1024 ** 3


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def tier_of(subscriber_row: dict | None) -> str:
    """The client's tier (rows subscribed before tiers default to basic)."""
    tier = ((subscriber_row or {}).get("tier") or "basic").strip().lower()
    return tier if tier in hosting_tiers.TIER_NAMES else "basic"


def shared_models(tier: str) -> list[str]:
    spec = hosting_tiers.default_by_tier(tier)
    return list(spec["shared_models"]) if spec else ["deepseek-v4-flash"]


def cap_usd(tier: str) -> float:
    """The tier's monthly COGS budget (env-tunable, dollar-denominated)."""
    spec = hosting_tiers.default_by_tier(tier)
    if spec is None:
        return 0.0
    return _float_env(spec["cap_env"], _DEFAULT_CAPS.get(tier, 0.0))


def used_usd(clerk_user_id: str) -> dict:
    """``{"month": "YYYY-MM", "cost_usd": float}`` for the current month."""
    return clients_store.subscriber_usage(clerk_user_id)


def bandwidth_tier(subscriber_row: dict | None) -> str:
    """The client's bandwidth add-on tier (rows without one default to small)."""
    tier = ((subscriber_row or {}).get("bandwidth") or "small").strip().lower()
    return tier if tier in _DEFAULT_BANDWIDTH_GB else "small"


def bandwidth_allowance_bytes(subscriber_row: dict | None) -> int:
    """The tier's monthly egress allowance in bytes (env-tunable)."""
    tier = bandwidth_tier(subscriber_row)
    gb = _float_env(f"SUBSCRIBER_BANDWIDTH_{tier.upper()}_GB",
                    _DEFAULT_BANDWIDTH_GB[tier])
    return int(gb * _GB)


def egress_used(clerk_user_id: str) -> int:
    """Metered egress bytes for the current month (persisted total)."""
    return clients_store.subscriber_egress_used(clerk_user_id)


def live_egress_used(clerk_user_id: str) -> int:
    """Current egress estimate = persisted month total + unsampled delta.

    The delta is the interface counter since the last 30 s sample, so an
    in-flight download counts even before the next sample is persisted.
    """
    from model_harness.web import egress
    return egress_used(clerk_user_id) + egress.unsampled_delta()


#: Warn band: at this fraction of the allowance the UI flags "approaching
#: limit"; at 100% the tool gate blocks heavy work.
_BANDWIDTH_WARN_FRACTION = 0.8


def bandwidth_snapshot(clerk_user_id: str, subscriber_row: dict | None,
                       *, live: bool = False) -> dict:
    """One bandwidth usage snapshot: tier, bytes, percent and the flags.

    ``live=True`` adds the unsampled counter delta (for the tool gate, so an
    in-flight download counts); ``live=False`` uses the persisted month total
    (for the badge).
    """
    allowance = bandwidth_allowance_bytes(subscriber_row)
    used = live_egress_used(clerk_user_id) if live else egress_used(clerk_user_id)
    pct = int(round(used / allowance * 100)) if allowance > 0 else 0
    return {
        "tier": bandwidth_tier(subscriber_row),
        "used_bytes": used,
        "allowance_bytes": allowance,
        "pct": pct,
        "warn": allowance > 0
        and used >= allowance * _BANDWIDTH_WARN_FRACTION
        and used < allowance,
        "over": allowance > 0 and used >= allowance,
    }


def bandwidth_tool_gate(clerk_user_id: str,
                        subscriber_row: dict | None) -> tuple[bool, str]:
    """``(allowed, message)`` for tool execution against the bandwidth allowance.

    Only heavy work (tools that download/upload) is gated — chat/inference
    stays open. Uses the live estimate so the boundary reflects an in-flight
    download, not just the last persisted 30 s sample.
    """
    snap = bandwidth_snapshot(clerk_user_id, subscriber_row, live=True)
    if snap["over"]:
        return False, (
            f"your plan's {snap['tier']} bandwidth allowance is used up this"
            " month — upgrade your plan to keep downloading or uploading data.")
    return True, ""


def _to_credits(cost_usd: float) -> int:
    return int(round(cost_usd / _CREDIT_USD))


def gate(model_id: str, clerk_user_id: str, has_own_key: bool,
         subscriber_row: dict | None) -> tuple[bool, str]:
    """Decide whether a subscriber may run ``model_id`` on the shared key.

    Returns ``(allowed, message)``. BYOK (own key) always passes; a model
    outside the tier's shared set is refused with an upgrade/BYOK hint;
    an exhausted dollar budget is refused with the same hint.
    """
    if has_own_key:
        return True, ""
    tier = tier_of(subscriber_row)
    label = (hosting_tiers.default_by_tier(tier) or {}).get("label") or tier
    models = shared_models(tier)
    if model_id not in models:
        included = ", ".join(models) if models else "no shared models"
        return False, (
            f"'{model_id}' is not included in your {label} plan"
            f" ({included}) — add your own provider key in Settings or"
            " upgrade your plan.")
    cap = cap_usd(tier)
    usage = used_usd(clerk_user_id)
    if cap > 0 and usage["cost_usd"] >= cap:
        return False, (
            "your plan's monthly credits are used up — add your own provider"
            " key in Settings (runs on your quota) or upgrade your plan.")
    return True, ""


def status(clerk_user_id: str, subscriber_row: dict | None) -> dict:
    """The customer-facing UI payload: tier, credits used/left, bandwidth, models."""
    tier = tier_of(subscriber_row)
    cap = cap_usd(tier)
    usage = used_usd(clerk_user_id)
    remaining = max(0.0, cap - usage["cost_usd"])
    bw = bandwidth_snapshot(clerk_user_id, subscriber_row)
    return {
        "tier": tier,
        "cap_credits": _to_credits(cap),
        "credits_used": _to_credits(usage["cost_usd"]),
        "credits_left": _to_credits(remaining),
        "month": usage["month"],
        "shared_models": shared_models(tier),
        "over_cap": cap > 0 and usage["cost_usd"] >= cap,
        "bandwidth": bw["tier"],
        "egress_bytes": bw["used_bytes"],
        "egress_allowance_bytes": bw["allowance_bytes"],
        "bandwidth_pct": bw["pct"],
        "bandwidth_warn": bw["warn"],
        "over_bandwidth": bw["over"],
    }
