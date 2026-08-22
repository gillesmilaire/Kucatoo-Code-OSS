"""Pay-hub provision hook receiver (hosting plan §7).

Kucatoo-Pay's provision hook (``DEPLOY_HOOK_URL``) POSTs here on
subscription grant/revoke with the shared bearer token
(``HOSTING_HOOK_TOKEN``). The route is exempt from the /api/* credential
guard (auth.py) and verifies the token itself.

Body (hub ``app/provision_hook.py``):

    grant  → {"event": "grant",  "slug": "<slug>", "email": "<payer>",
              "plan": "plus_quarterly", "bandwidth": "large", "storage_gb": 2}
    revoke → {"event": "revoke", "slug": "<slug>", "email": "<payer>"}

- **grant** provisions the client VM through the same path as the Sites
  tab (``routes_fly.run_provision``). The hub already verified the
  entitlement, so the price gate is skipped (``require_price=False``).
  The tier is resolved from the purchased ``plan`` key (its first segment:
  micro/basic/plus/pro); when ``plan`` is absent it falls back to the
  client's stored price → tier, else Basic. Volume = the tier default +
  ``storage_gb`` extra GB, snapped up to the nearest offered fly size.
  ``bandwidth`` is recorded in the audit (fly has no bandwidth API — it is
  metered later, not enforced here). Idempotent-ish: a client that already
  has a ``fly_app`` is left alone (recorded, not re-provisioned).
- **revoke** suspends the app (REST ``suspend_app``); with only the
  flyctl fallback the event is recorded and the suspend is left to the
  operator (set ``FLY_API_TOKEN`` for automation).

Every hook call is audited to ``deployment_events`` (operator "pay-hub").
"""

from __future__ import annotations

import hmac
import logging
import os

from flask import Blueprint, jsonify, request

from model_harness.web import clients as clients_store
from model_harness.web import fly_client
from model_harness.web import hosting_tiers
from model_harness.web import routes_fly

logger = logging.getLogger(__name__)

bp = Blueprint("hosting", __name__)


def _hook_token() -> str:
    return (os.environ.get("HOSTING_HOOK_TOKEN") or "").strip()


def _presented_token() -> str:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def _tier_from_plan(plan: str) -> str | None:
    """``plus_quarterly`` -> ``plus`` when it names a known tier."""
    tier = (plan or "").split("_", 1)[0].strip().lower()
    return tier if tier in hosting_tiers.TIER_NAMES else None


def _tier_from_price(row: dict) -> str | None:
    """The stored price_id mapped back to a tier via the tier price envs."""
    for spec in hosting_tiers.TIER_DEFAULTS:
        if row.get("price_id") and \
                hosting_tiers.tier_price_id(spec["tier"]) == row["price_id"]:
            return spec["tier"]
    return None


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _snap_volume(total: int, offered) -> int:
    """Snap a requested total-GB up to the nearest offered fly volume size."""
    sizes = sorted(int(s) for s in (offered or ()))
    if not sizes:
        return max(int(total), 1)
    for size in sizes:
        if total <= size:
            return size
    return sizes[-1]


@bp.post("/api/hosting/hook")
def api_hosting_hook():
    token = _hook_token()
    if not token:
        return jsonify({"ok": False,
                        "error": "hook_not_configured: set HOSTING_HOOK_TOKEN."}), 503
    presented = _presented_token()
    if not presented or not hmac.compare_digest(presented, token):
        logger.warning("pay-hub hook: invalid token (len %d)", len(presented))
        return jsonify({"ok": False, "error": "invalid hook token."}), 401

    body = request.get_json(silent=True) or {}
    event = str(body.get("event") or "").strip().lower()
    email = (body.get("email") or "").strip()

    if event == "grant":
        if not email:
            return jsonify({"ok": False, "error": "grant requires an email."}), 400
        row = clients_store.ensure_client(email, status="active")
        if row is None:
            return jsonify({"ok": False, "error": "failed to ensure client row."}), 500
        # A client that already has an app is not re-provisioned.
        if row.get("fly_app"):
            clients_store.record_deployment_event(
                "hook_grant_skipped", fly_app=row["fly_app"],
                operator="pay-hub",
                detail=f"client {email} already provisioned")
            return jsonify({"ok": True, "event": "grant", "skipped": True,
                            "fly_app": row["fly_app"]})

        # Tier: the hub's grant payload carries the purchased plan key
        # (e.g. "plus_quarterly"); fall back to the client's stored price
        # mapped to a tier, else Basic. Volume = the tier default + any
        # extra disk GB, snapped up to the nearest offered fly size.
        plan = (body.get("plan") or "").strip().lower()
        tier = (_tier_from_plan(plan)
                or _tier_from_price(row)
                or "basic")
        spec = hosting_tiers.default_by_tier(tier) or {}
        default_volume = int(spec.get("volume_gb") or 2)
        extra_gb = _as_int(body.get("storage_gb")) or 0
        volume_gb = _snap_volume(default_volume + extra_gb,
                                 spec.get("volumes_gb") or (1, 2, 3, 5))
        params, tier_error = hosting_tiers.resolve_tier(
            tier, volume_gb, clients_store.list_tier_config(),
            require_price=False)  # the hub is the gate
        if tier_error:
            return jsonify({"ok": False, "error": tier_error}), 400

        raw_name = (body.get("slug") or "").strip() or email.split("@", 1)[0]
        name = routes_fly._normalize_name(raw_name)
        if not name.startswith(routes_fly._prefix()):
            name = routes_fly._prefix() + name
        subdomain = (body.get("subdomain") or "").strip() or email.split("@", 1)[0]
        hook_body = {"subdomain": subdomain}
        gate_notes = ["pay-hub grant (entitlement verified by the hub)"]
        if body.get("bandwidth"):
            gate_notes.append(f"bandwidth={body.get('bandwidth')}")
        if extra_gb:
            gate_notes.append(f"extra disk +{extra_gb} GB")
        return routes_fly.run_provision(
            name, params, hook_body, customer=email,
            gate_notes=gate_notes,
            operator="pay-hub")

    if event == "revoke":
        row = clients_store.find_client(email) if email else None
        fly_app = row.get("fly_app") if row else None
        client = routes_fly._fly_client()
        note = ""
        if fly_app and client is not None:
            try:
                client.suspend_app(fly_app)
                note = "suspended"
            except fly_client.FlyAPIError as exc:
                note = f"suspend failed: {exc}"
        elif fly_app:
            note = ("suspend needs FLY_API_TOKEN (flyctl fallback has no"
                    " suspend) — recorded for the operator")
        else:
            note = "no client row / fly_app found"
        clients_store.record_deployment_event(
            "hook_revoke", fly_app=fly_app, operator="pay-hub", detail=note)
        return jsonify({"ok": True, "event": "revoke",
                        "fly_app": fly_app, "note": note})

    return jsonify({"ok": False,
                    "error": f"unknown event '{event}' (expected grant|revoke)."}), 400
