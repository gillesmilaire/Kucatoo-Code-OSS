"""Pay-hub provision hook receiver (hosting plan §7).

Kucatoo-Pay's provision hook (``DEPLOY_HOOK_URL``) POSTs here on
subscription grant/revoke with the shared bearer token
(``HOSTING_HOOK_TOKEN``). The route is exempt from the /api/* credential
guard (auth.py) and verifies the token itself.

Body (hub ``app/provision_hook.py``):

    grant  → {"event": "grant",  "slug": "<slug>", "email": "<payer>",
              "plan": "plus_quarterly", "bandwidth": "large", "storage_gb": 2}
    change → {"event": "change", "slug": "<slug>", "email": "<payer>",
              "plan": "basic_monthly", "bandwidth": "medium", "storage_gb": 0}
    revoke → {"event": "revoke", "slug": "<slug>", "email": "<payer>"}

- **grant** provisions the client VM through the same path as the Sites
  tab (``routes_fly.run_provision``), OR — when the client already has a
  ``fly_app`` — applies the new shape as a tier change (upgrade/downgrade).
  A client in the termination grace window is resumed (pending deletion
  cleared). The tier is resolved from the purchased ``plan`` key (its first
  segment: micro/basic/plus/pro); when ``plan`` is absent it falls back to
  the client's stored price → tier, else Basic. Volume = the tier default +
  ``storage_gb`` extra GB, snapped up to the nearest offered fly size.
  ``bandwidth`` is persisted on the client row (metered app-side later).
- **change** applies a plan change (upgrade/downgrade) to an already-
  provisioned VM via ``routes_fly.change_client_tier`` (memory up/down,
  image swap, volume extend-only).
- **revoke** (subscription deleted) enters the **1-week grace**: the VM
  stays running for read/download, ``status`` becomes ``pending_deletion``,
  and the sweep destroys it once ``TERMINATION_GRACE_DAYS`` elapses. Resume
  within the window = a new grant (re-subscribe).

Every hook call is audited to ``deployment_events`` (operator "pay-hub").
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from datetime import datetime, timedelta, timezone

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


def _unique_slug(client_id: int | None) -> str:
    """A stable, readable, un-guessable customer slug.

    ``client-{32000 + id:09d}-{6 lowercase letters}`` — the sequential part is
    the DB autoincrement id (offset by 32000 so early ids don't read as "1"),
    and the 6-letter CSPRNG suffix is the anti-guess component (~26^6 ≈ 309M).
    Generated once, never changed. The full slug is still checked for
    uniqueness, re-rolling the suffix on the (astronomically unlikely) collision.
    """
    import secrets
    import string
    while True:
        suffix = "".join(
            secrets.choice(string.ascii_lowercase) for _ in range(6))
        slug = f"client-{32000 + (client_id or 0):09d}-{suffix}"
        if not clients_store.slug_exists(slug):
            return slug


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
    subscription_id = (body.get("subscription_id") or "").strip() or None
    # The instance key: one row per subscription (multi-instance). Falls back
    # to email for legacy single-instance hook payloads.
    identifier = subscription_id or email

    if event == "grant":
        if not email:
            return jsonify({"ok": False, "error": "grant requires an email."}), 400
        # The customer's chosen display name rides the checkout metadata; a
        # blank/invalid value falls back to the store's default word-pair.
        display_name = None
        raw_name = body.get("display_name")
        if raw_name:
            display_name, _name_err = clients_store.sanitize_display_name(raw_name)
        row = clients_store.ensure_client(
            email, stripe_subscription_id=subscription_id, status="active",
            display_name=display_name)
        if row is None:
            return jsonify({"ok": False, "error": "failed to ensure client row."}), 500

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

        # Persist the purchased bandwidth tier so the meter knows the
        # allowance (small/medium/large); unknown keys keep the stored value.
        bandwidth = (body.get("bandwidth") or "").strip().lower()
        if bandwidth:
            clients_store.update_client_deployment(identifier, bandwidth=bandwidth)

        # Re-subscribe within the termination grace window → resume: clear
        # the pending deletion (back to active) before the shape is applied.
        if (row.get("status") or "") == clients_store.PENDING_DELETION:
            clients_store.cancel_deletion(identifier)

        # Already provisioned → this is an upgrade/downgrade (or resume):
        # change the existing VM to the new shape instead of re-provisioning.
        if row.get("fly_app"):
            return routes_fly.change_client_tier(row, params, operator="pay-hub")

        # First provision. The app name and subdomain come from a stable,
        # un-guessable slug stored on the row (generated once, never changes).
        slug = row.get("slug")
        if not slug:
            slug = _unique_slug(row.get("id"))
            clients_store.update_client_deployment(identifier, slug=slug)
        name = routes_fly._prefix() + slug  # already lowercase, no normalize needed
        subdomain = slug
        hook_body = {"subdomain": subdomain}
        if body.get("region"):
            hook_body["region"] = body.get("region")
        gate_notes = ["pay-hub grant (entitlement verified by the hub)"]
        if bandwidth:
            gate_notes.append(f"bandwidth={bandwidth}")
        if extra_gb:
            gate_notes.append(f"extra disk +{extra_gb} GB")
        return routes_fly.run_provision(
            name, params, hook_body, customer=identifier,
            gate_notes=gate_notes,
            operator="pay-hub")

    if event == "change":
        # A plan change (upgrade/downgrade via the Customer Portal or a new
        # checkout): apply the new shape to the already-provisioned VM.
        row = clients_store.find_client(identifier) if identifier else None
        if row is None or not row.get("fly_app"):
            return jsonify({"ok": False, "error":
                            "no provisioned client row for change."}), 400
        plan = (body.get("plan") or "").strip().lower()
        tier = (_tier_from_plan(plan) or _tier_from_price(row) or "basic")
        spec = hosting_tiers.default_by_tier(tier) or {}
        default_volume = int(spec.get("volume_gb") or 2)
        extra_gb = _as_int(body.get("storage_gb")) or 0
        volume_gb = _snap_volume(default_volume + extra_gb,
                                 spec.get("volumes_gb") or (1, 2, 3, 5))
        params, tier_error = hosting_tiers.resolve_tier(
            tier, volume_gb, clients_store.list_tier_config(),
            require_price=False)
        if tier_error:
            return jsonify({"ok": False, "error": tier_error}), 400
        bandwidth = (body.get("bandwidth") or "").strip().lower()
        if bandwidth:
            clients_store.update_client_deployment(identifier, bandwidth=bandwidth)
        return routes_fly.change_client_tier(row, params, operator="pay-hub")

    if event == "revoke":
        # Subscription deleted → 1-week grace ("limbo"): keep the VM running
        # so the customer can still read/download their workspace, clear the
        # active status (shared-model access is gated), and schedule destroy
        # once the grace window elapses. Resume within the week = re-subscribe
        # (the grant handler above clears the pending deletion).
        row = clients_store.find_client(identifier) if identifier else None
        if row is None:
            return jsonify({"ok": False, "error": "no client row for revoke."}), 400
        fly_app = row.get("fly_app")
        due = (datetime.now(timezone.utc) +
               timedelta(days=routes_fly._termination_grace_days())).strftime(
                   "%Y-%m-%dT%H:%M:%SZ")
        clients_store.schedule_deletion(identifier, due)
        clients_store.record_deployment_event(
            "hook_revoke_limbo", fly_app=fly_app, operator="pay-hub",
            detail=json.dumps({
                "deletion_scheduled_at": due,
                "note": "grace window — VM stays up for read/download"}))
        return jsonify({"ok": True, "event": "revoke", "fly_app": fly_app,
                        "status": "pending_deletion",
                        "deletion_scheduled_at": due})

    return jsonify({"ok": False,
                    "error": f"unknown event '{event}' (expected grant|revoke)."}), 400
