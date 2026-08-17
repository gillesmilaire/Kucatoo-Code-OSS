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

Tier → shared models (hosting_tiers.TIER_DEFAULTS):
    micro  = none (BYOK only)
    basic  = deepseek-v4-flash                    (cap default $6)
    plus   = flash + deepseek-v4-pro              (cap default $10)
    pro    = flash + deepseek-v4-pro              (cap default $15)

A user's OWN provider key always bypasses the gate (BYOK runs on their
quota — wired in the query path already).
"""

from __future__ import annotations

import os

from model_harness.web import clients as clients_store
from model_harness.web import hosting_tiers

#: Fallback budgets when the tier's env var is unset (dollars of COGS).
_DEFAULT_CAPS = {
    "micro": 0.0,
    "basic": 6.0,
    "plus": 10.0,
    "pro": 15.0,
}

#: Fallback blended rate when the Flash rate card is unavailable
#: (USD per 1M tokens, 60/40 input/output mix, pre-cache). The REAL
#: estimate derives from DEEPSEEK_V4_FLASH.cost_per_1k_* so it tracks the
#: provider rate card — recalibrate core/config.py after every provider
#: repricing (DeepSeek's peak/off-peak card changed 2026-08-17).
_FLASH_BLENDED_USD_PER_1M_FALLBACK = 3.6


def _flash_blended_usd_per_1m() -> float:
    """Blended Flash sticker rate per 1M tokens, derived from the registry
    rate card (60% input / 40% output, no cache discount — the customer-
    facing token estimate stays conservative)."""
    try:
        from model_harness.core.config import DEEPSEEK_V4_FLASH
        return (0.6 * DEEPSEEK_V4_FLASH.cost_per_1k_input
                + 0.4 * DEEPSEEK_V4_FLASH.cost_per_1k_output) * 1000.0
    except Exception:  # noqa: BLE001 — the estimate is cosmetic
        return _FLASH_BLENDED_USD_PER_1M_FALLBACK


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
            "your plan's shared-model quota is exhausted for this month —"
            " add your own provider key in Settings (runs on your quota)"
            " or upgrade your plan.")
    return True, ""


def status(clerk_user_id: str, subscriber_row: dict | None) -> dict:
    """The UI payload: tier, budget, spend this month, tokens-left estimate."""
    tier = tier_of(subscriber_row)
    cap = cap_usd(tier)
    usage = used_usd(clerk_user_id)
    remaining = max(0.0, cap - usage["cost_usd"])
    return {
        "tier": tier,
        "cap_usd": round(cap, 2),
        "used_usd": round(usage["cost_usd"], 2),
        "month": usage["month"],
        "remaining_usd": round(remaining, 2),
        "shared_models": shared_models(tier),
        "approx_tokens_left": (
            int(remaining / _flash_blended_usd_per_1m() * 1_000_000)
            if cap > 0 else 0),
        "over_cap": cap > 0 and usage["cost_usd"] >= cap,
    }
