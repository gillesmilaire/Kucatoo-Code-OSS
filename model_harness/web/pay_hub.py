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


def portal_url(email: str, return_url: str) -> str | None:
    """The Stripe Customer Portal URL for a customer, brokered S2S by the hub.

    Existing customers manage/upgrade/downgrade through the portal so Stripe
    prorates (upgrades immediately, downgrades at period end) instead of the
    checkout stacking a second subscription. Returns None on any failure —
    callers fail open with a clear message.
    """
    email = (email or "").strip()
    if not email or not configured():
        return None
    try:
        resp = requests.post(
            f"{_hub_url()}/api/portal",
            json={"email": email, "product": product(),
                  "return_url": return_url},
            headers={"Authorization":
                     f"Bearer {(os.environ.get('PAY_HUB_API_KEY') or '').strip()}"},
            timeout=_REQUEST_TIMEOUT,
        )
        if resp.status_code >= 400:
            logger.warning("pay hub portal -> HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return None
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("pay hub portal call failed: %s", exc)
        return None
    if not isinstance(payload, dict):
        return None
    return payload.get("portal_url") or None


def checkout_url(
    email: str,
    plan: str,
    return_url: str,
    bandwidth: str | None = None,
    storage_gb: int | None = None,
    idempotency_token: str | None = None,
    display_name: str | None = None,
    region: str | None = None,
) -> str | None:
    """A Stripe Checkout URL for a NEW subscription, brokered S2S by the hub.

    Multi-instance: each checkout creates a fresh subscription (a new
    instance), distinct from the customer's existing ones. ``idempotency_token``
    (client-generated) makes each intent unique so a customer can buy several
    instances of the SAME tier. ``display_name`` (optional) labels the instance
    for the customer; ``region`` (optional) picks its fly.io region. Both ride
    the checkout metadata through to the grant hook.
    Returns None on any failure — callers fail open with a clear message.
    """
    email = (email or "").strip()
    plan = (plan or "").strip()
    if not email or not plan or not configured():
        return None
    payload: dict = {
        "product": product(),
        "price": plan,
        "email": email,
        "return_url": return_url,
    }
    if bandwidth:
        payload["bandwidth"] = bandwidth
    if storage_gb:
        payload["storage_gb"] = storage_gb
    if idempotency_token:
        payload["idempotency_token"] = idempotency_token
    if display_name:
        payload["display_name"] = display_name
    if region:
        payload["region"] = region
    try:
        resp = requests.post(
            f"{_hub_url()}/api/checkout",
            json=payload,
            timeout=_REQUEST_TIMEOUT,
        )
        if resp.status_code >= 400:
            logger.warning("pay hub checkout -> HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return None
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("pay hub checkout call failed: %s", exc)
        return None
    if not isinstance(body, dict):
        return None
    return body.get("checkout_url") or None


def change_plan(email: str, plan: str, bandwidth: str | None = None,
                storage_gb: int | None = None) -> tuple[bool, str]:
    """Prorated plan change via the hub's ``POST /api/subscription/change``.

    The hub updates the subscription items with proration (no hosted Portal);
    its ``subscription.updated`` webhook then fires the ``change`` provision
    hook to re-shape the VM. Returns ``(ok, message)``.
    """
    email = (email or "").strip()
    plan = (plan or "").strip()
    if not email or not configured():
        return False, "billing not configured (PAY_HUB_URL/PAY_HUB_API_KEY)"
    if not plan:
        return False, "plan is required"
    payload: dict = {"email": email, "product": product(), "price": plan}
    if bandwidth:
        payload["bandwidth"] = bandwidth
    if storage_gb:
        payload["storage_gb"] = storage_gb
    try:
        resp = requests.post(
            f"{_hub_url()}/api/subscription/change",
            json=payload,
            headers={"Authorization":
                     f"Bearer {(os.environ.get('PAY_HUB_API_KEY') or '').strip()}"},
            timeout=_REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        logger.warning("pay hub change plan failed: %s", exc)
        return False, "billing hub unreachable"
    if resp.status_code >= 400:
        detail = ""
        try:
            body = resp.json()
            detail = (body or {}).get("detail") or ""
        except ValueError:
            body = None
        detail = detail or (resp.text or "")[:200]
        logger.warning("pay hub change plan -> HTTP %s: %s",
                       resp.status_code, detail)
        return False, detail or f"billing hub HTTP {resp.status_code}"
    return True, ""
