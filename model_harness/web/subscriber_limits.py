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
    """The customer-facing UI payload: tier, credits used/left, models."""
    tier = tier_of(subscriber_row)
    cap = cap_usd(tier)
    usage = used_usd(clerk_user_id)
    remaining = max(0.0, cap - usage["cost_usd"])
    return {
        "tier": tier,
        "cap_credits": _to_credits(cap),
        "credits_used": _to_credits(usage["cost_usd"]),
        "credits_left": _to_credits(remaining),
        "month": usage["month"],
        "shared_models": shared_models(tier),
        "over_cap": cap > 0 and usage["cost_usd"] >= cap,
    }
