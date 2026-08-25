"""
Billing routes — the Stripe spine for the reseller (hosted subscription)
stage. The Kucatoo-Code core is open source; these routes let the operator
sell hosted subscriptions and record Stripe subscription state against
client deployments (fly.io subdomain/app assigned later).

Routes (blueprint ``billing``):

- ``POST /api/billing/checkout`` — create a Stripe Checkout Session
  (mode=subscription) and return its hosted URL. Authenticated (normal
  /api/* guard).
- ``POST /api/billing/webhook`` — Stripe event receiver. Exempt from the
  /api/* auth guard (Stripe can't sign in); the handler verifies the
  ``Stripe-Signature`` header itself (HMAC-SHA256, v1 scheme).
- ``GET  /api/billing/clients`` — operator view of the clients table.
  Authenticated (normal /api/* guard).

Stripe REST calls use ``requests`` (already a dependency) — the stripe pip
package is intentionally not added. The feature is off when
``STRIPE_SECRET_KEY`` is unset; the webhook additionally needs
``STRIPE_WEBHOOK_SECRET``. See ``.env.example``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time

import requests
from flask import Blueprint, g, jsonify, redirect, request

from model_harness.web import clients as clients_store
from model_harness.web import pay_hub
from model_harness.web.routes_common import public_base_url

logger = logging.getLogger(__name__)

bp = Blueprint("billing", __name__)

STRIPE_API = "https://api.stripe.com/v1"

#: Stripe webhook signature tolerance (seconds), per Stripe's docs.
SIGNATURE_TOLERANCE = 300

_REQUEST_TIMEOUT = 15


def set_data_dir(data_dir) -> None:
    """Point the clients store at ``<data_dir>/clients.db`` (per app)."""
    clients_store.set_db_path(data_dir)


# ── configuration ──────────────────────────────────────────────────────

def stripe_secret_key() -> str | None:
    raw = os.environ.get("STRIPE_SECRET_KEY")
    return raw.strip() if raw and raw.strip() else None


def webhook_secret() -> str | None:
    raw = os.environ.get("STRIPE_WEBHOOK_SECRET")
    return raw.strip() if raw and raw.strip() else None


def stripe_price_id() -> str | None:
    raw = os.environ.get("STRIPE_PRICE_ID")
    return raw.strip() if raw and raw.strip() else None


def stripe_configured() -> bool:
    return bool(stripe_secret_key() and stripe_price_id())


def update_subscription_price(subscription_id: str, price_id: str) -> tuple[bool, str | None]:
    """Switch a subscription to a new price with proration on.

    Returns ``(ok, error_message)``. Stripe changes prices by replacing
    the subscription item's price, so the item id is fetched first. Used
    by the tier-change flow (plan §3): billing moves BEFORE the fly.io
    change, and the caller reverts with the old price when the infra
    change fails — billing and infra must never disagree silently.
    """
    if not subscription_id or not price_id:
        return False, "subscription_id and price_id are required"
    if not stripe_configured():
        return False, "billing not configured"
    try:
        sub = _stripe_get(f"/subscriptions/{subscription_id}")
    except requests.RequestException as exc:
        return False, f"fetch subscription failed: {exc}"
    items = ((sub or {}).get("items") or {}).get("data") or []
    item_id = items[0].get("id") if items else None
    if not item_id:
        return False, "subscription has no items"
    data = {
        "items[0][id]": item_id,
        "items[0][price]": price_id,
        "proration_behavior": "always_invoice",
    }
    try:
        _stripe_post(f"/subscriptions/{subscription_id}", data)
    except requests.RequestException as exc:
        return False, str(exc)
    return True, None


def _default_url(fallback_path: str = "/") -> str:
    """Success/cancel URL default: ``<scheme>://<request host><path>``."""
    return f"{request.scheme}://{request.host}{fallback_path}"


# ── Stripe REST helpers ────────────────────────────────────────────────

def _stripe_post(path: str, data: dict) -> dict:
    resp = requests.post(
        f"{STRIPE_API}{path}",
        data=data,
        auth=(stripe_secret_key(), ""),
        timeout=_REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _stripe_get(path: str) -> dict:
    resp = requests.get(
        f"{STRIPE_API}{path}",
        auth=(stripe_secret_key(), ""),
        timeout=_REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


# ── webhook signature verification (Stripe v1 scheme) ─────────────────

def verify_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    """Verify the ``Stripe-Signature`` header (``t=<ts>,v1=<sig>[,v1=...]``).

    The signature is HMAC-SHA256 of ``"{timestamp}.{raw_body}"`` with the
    webhook signing secret; timestamps older than the tolerance are
    rejected (replay protection).
    """
    if not header:
        return False
    timestamp = None
    signatures = []
    for part in header.split(","):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        if key.strip() == "t":
            timestamp = value.strip()
        elif key.strip() == "v1":
            signatures.append(value.strip())
    if not timestamp or not signatures:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > SIGNATURE_TOLERANCE:
        return False
    signed_payload = timestamp.encode() + b"." + raw_body
    expected = hmac.new(
        secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


# ── routes ─────────────────────────────────────────────────────────────

@bp.post("/api/billing/checkout")
def checkout():
    """Create a Stripe Checkout Session and return its hosted URL."""
    if not stripe_configured():
        return jsonify({
            "ok": False,
            "error": "billing_not_configured",
            "detail": "Set STRIPE_SECRET_KEY and STRIPE_PRICE_ID to enable billing.",
        }), 503
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip() or None
    clerk_user_id = (body.get("clerk_user_id") or "").strip() or None
    subdomain = (body.get("subdomain") or "").strip() or None

    success = os.environ.get("STRIPE_SUCCESS_URL") or _default_url("/")
    cancel = os.environ.get("STRIPE_CANCEL_URL") or _default_url("/")

    data = {
        "mode": "subscription",
        "line_items[0][price]": stripe_price_id(),
        "line_items[0][quantity]": "1",
        "success_url": success,
        "cancel_url": cancel,
    }
    # Stripe expands {CHECKOUT_SESSION_ID} in the success URL when present.
    if "{CHECKOUT_SESSION_ID}" not in success:
        sep = "&" if "?" in success else "?"
        data["success_url"] = (
            f"{success}{sep}session_id={{CHECKOUT_SESSION_ID}}")
    if email:
        data["customer_email"] = email
    if clerk_user_id:
        data["metadata[clerk_user_id]"] = clerk_user_id
    if subdomain:
        data["metadata[subdomain]"] = subdomain

    try:
        session = _stripe_post("/checkout/sessions", data)
    except requests.RequestException as exc:
        # Stripe's error body carries the real reason (e.g. "No such price"
        # on a test-key/live-price mismatch) — log it, keep the response tidy.
        stripe_body = getattr(getattr(exc, "response", None), "text", "")
        logger.warning("Stripe checkout session failed: %s — %s", exc,
                       stripe_body[:500])
        return jsonify({
            "ok": False,
            "error": "stripe_error",
            "detail": str(exc),
        }), 502
    return jsonify({"ok": True, "url": session.get("url"),
                    "id": session.get("id")})


@bp.post("/api/billing/webhook")
def webhook():
    """Stripe event receiver. Auth IS the signature check (guard-exempt)."""
    secret = webhook_secret()
    if not secret:
        return jsonify({
            "ok": False,
            "error": "webhook_not_configured",
            "detail": "STRIPE_WEBHOOK_SECRET is not set.",
        }), 503
    raw_body = request.get_data()  # BEFORE any json parsing — signature input
    if not verify_signature(
            raw_body, request.headers.get("Stripe-Signature"), secret):
        logger.warning(
            "Stripe webhook: invalid_signature (secret ends …%s, header %s)",
            secret[-4:], "present" if request.headers.get("Stripe-Signature")
            else "MISSING")
        return jsonify({"ok": False, "error": "invalid_signature"}), 400

    try:
        event = json.loads(raw_body)
    except ValueError:
        return jsonify({"ok": False, "error": "invalid_payload"}), 400

    event_type = event.get("type") or ""
    obj = (event.get("data") or {}).get("object") or {}

    if event_type == "checkout.session.completed":
        _handle_checkout_completed(obj)
    elif event_type == "customer.subscription.updated":
        _handle_subscription_status(obj)
    elif event_type == "customer.subscription.deleted":
        _handle_subscription_status(obj, deleted=True)
    # Handled or ignored: always 200 after a verified signature, so Stripe
    # does not retry event types we don't care about.
    return jsonify({"received": True})


def _handle_checkout_completed(session: dict) -> None:
    customer_id = session.get("customer")
    if not customer_id:
        return
    subscription_id = session.get("subscription")
    metadata = session.get("metadata") or {}
    email = (session.get("customer_email")
             or (session.get("customer_details") or {}).get("email"))
    status = None
    price_id = None
    # Fetch the subscription for the authoritative status/price when the
    # API is reachable; fail open (record from the session) when it isn't.
    if subscription_id and stripe_secret_key():
        try:
            sub = _stripe_get(f"/subscriptions/{subscription_id}")
            status = sub.get("status")
            items = (sub.get("items") or {}).get("data") or []
            if items:
                price_id = (items[0].get("price") or {}).get("id")
        except requests.RequestException as exc:
            logger.warning("Stripe subscription fetch failed: %s", exc)
    if status is None:
        status = session.get("status") or "active"
    clients_store.upsert_from_subscription(
        stripe_customer_id=customer_id,
        stripe_subscription_id=subscription_id,
        email=email,
        clerk_user_id=metadata.get("clerk_user_id"),
        subdomain=metadata.get("subdomain"),
        price_id=price_id or stripe_price_id(),
        status=status,
    )


def _handle_subscription_status(subscription: dict, deleted: bool = False) -> None:
    customer_id = subscription.get("customer")
    if not customer_id:
        return
    status = "canceled" if deleted else (subscription.get("status") or "active")
    clients_store.set_status_by_customer(customer_id, status)


@bp.get("/api/billing/clients")
def list_clients():
    """Operator view: every recorded client subscription."""
    return jsonify({"ok": True, "clients": clients_store.list_clients()})


@bp.get("/api/billing/manage")
def manage_plan():
    """Open the customer's Stripe Customer Portal (prorated plan changes).

    Existing customers manage/upgrade/downgrade through the portal so Stripe
    prorates — upgrades immediately, downgrades at period end — instead of the
    hub checkout stacking a second subscription. Requires a signed-in Clerk
    user whose email is the billing identity (identity bridge #6).
    """
    clerk_user_id = getattr(g, "clerk_user_id", None)
    email = getattr(g, "clerk_email", None)
    if not clerk_user_id or not email:
        return jsonify({"ok": False, "error":
                        "sign_in_required: manage plan needs a signed-in account"}), 401
    if not pay_hub.configured():
        return jsonify({"ok": False, "error":
                        "billing_not_configured: set PAY_HUB_URL and PAY_HUB_API_KEY"}), 503
    return_url = f"{public_base_url()}/billing/return"
    portal = pay_hub.portal_url(email, return_url)
    if not portal:
        return jsonify({"ok": False, "error":
                        "could not open the billing portal (hub unreachable)"}), 502
    # Return the URL as JSON so the frontend can fetch it with the Clerk JWT
    # (apiFetch) and then navigate — a top-level navigation can't carry the
    # Authorization header, so a redirect here would 401.
    return jsonify({"ok": True, "portal_url": portal})


@bp.post("/api/billing/change")
def change_plan():
    """Prorated plan change (upgrade/downgrade) via the hub's subscription API.

    The customer picks a plan + add-ons on our side (Clerk-authenticated); we
    S2S the change to the hub, which updates the subscription items prorated.
    The hub's ``subscription.updated`` webhook then re-shapes the VM.
    """
    clerk_user_id = getattr(g, "clerk_user_id", None)
    email = getattr(g, "clerk_email", None)
    if not clerk_user_id or not email:
        return jsonify({"ok": False, "error":
                        "sign_in_required: plan change needs a signed-in account"}), 401
    if not pay_hub.configured():
        return jsonify({"ok": False, "error":
                        "billing_not_configured: set PAY_HUB_URL and PAY_HUB_API_KEY"}), 503
    body = request.get_json(silent=True) or {}
    plan = (body.get("plan") or "").strip()
    bandwidth = (body.get("bandwidth") or "").strip() or None
    storage_gb = body.get("storage_gb")
    if not plan:
        return jsonify({"ok": False, "error": "plan is required"}), 400
    ok, message = pay_hub.change_plan(email, plan, bandwidth, storage_gb)
    if not ok:
        return jsonify({"ok": False, "error": message}), 502
    return jsonify({"ok": True})
