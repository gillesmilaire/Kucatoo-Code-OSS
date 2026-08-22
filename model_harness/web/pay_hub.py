"""Kucatoo-Pay hub client — the S2S entitlement poll (hosting plan §7).

Contract (hub ``app/routers/entitlements.py``):

    POST {PAY_HUB_URL}/v1/entitlements
    Authorization: Bearer <PAY_HUB_API_KEY>   (per-product key)
    {"customer_email": "<email>", "product": PAY_HUB_PRODUCT}

    -> {"entitled": bool,
        "status": "active" | "trialing" | "past_due" | "canceled" | "none",
        "plan": str | None, "current_period_end": iso | None,
        "customer_id": str | None}

``entitled`` is True for active/trialing/past_due (the hub keeps access
during payment-failed grace — past_due still counts).

Fail-open discipline: the lookup returns None when the hub is
unconfigured or unreachable, and callers fall back to the embedded
clients.db check — a hub hiccup must never silently block (or silently
approve) a deploy. Responses are cached for the hub's documented
``ENTITLEMENT_CACHE_MAX_AGE`` (default 60 s).
"""

from __future__ import annotations

import logging
import os
import time

import requests

logger = logging.getLogger(__name__)

#: In-process cache: email → (expires_monotonic, payload).
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL = 60.0  # the hub's default ENTITLEMENT_CACHE_MAX_AGE
_REQUEST_TIMEOUT = 10


def configured() -> bool:
    """True when both the hub URL and the per-product API key are set."""
    return bool((os.environ.get("PAY_HUB_URL") or "").strip()
                and (os.environ.get("PAY_HUB_API_KEY") or "").strip())


def product() -> str:
    return (os.environ.get("PAY_HUB_PRODUCT") or "coder").strip()


def hub_url() -> str:
    """The customer-facing hub URL for the upgrade / manage-plan link.

    Follows ``PAY_HUB_URL`` when set; otherwise falls back to the
    production hub so the Settings/upgrade links always point somewhere
    sensible (including local dev).
    """
    env = (os.environ.get("PAY_HUB_URL") or "").strip().rstrip("/")
    return env or "https://pay.kucatoo.ai"


def _hub_url() -> str:
    return (os.environ.get("PAY_HUB_URL") or "").strip().rstrip("/")


def entitlement(email: str, *, cache: bool = True) -> dict | None:
    """The hub's entitlement row for an email, or None (unconfigured/failed).

    Never raises — hub errors are logged and the caller decides the
    fallback (the deploy gate falls back to the local clients.db check).
    """
    email = (email or "").strip()
    if not email or not configured():
        return None
    now = time.monotonic()
    if cache:
        hit = _CACHE.get(email)
        if hit and hit[0] > now:
            return hit[1]
    try:
        resp = requests.post(
            f"{_hub_url()}/v1/entitlements",
            json={"customer_email": email, "product": product()},
            headers={"Authorization":
                     f"Bearer {(os.environ.get('PAY_HUB_API_KEY') or '').strip()}"},
            timeout=_REQUEST_TIMEOUT,
        )
        if resp.status_code >= 400:
            logger.warning("pay hub entitlement -> HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return None
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("pay hub entitlement call failed: %s", exc)
        return None
    if not isinstance(payload, dict):
        return None
    _CACHE[email] = (now + _CACHE_TTL, payload)
    return payload


def entitled(email: str) -> tuple[bool, dict | None]:
    """``(is_entitled, payload)`` — payload is None when the hub couldn't
    answer (unconfigured, unreachable, error), so callers can tell "no"
    from "unknown". """
    payload = entitlement(email)
    if payload is None:
        return False, None
    return bool(payload.get("entitled")), payload
