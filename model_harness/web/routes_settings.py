"""
Settings routes: per-user BYOK provider API keys (``/api/settings/keys``).

Signed-in Clerk users store their own provider keys (Settings page);
``web/auth.py`` loads them into the request-scoped override map
(``core/user_keys.py``) so ``ProviderConfig`` resolves the user's key for
the rest of the request. Full keys never leave the server — the GET
endpoint returns masked hints only.
"""

from __future__ import annotations

import json
import logging
import re

from flask import Blueprint, g, jsonify, request

from model_harness import feature_flags
from model_harness.core.config import DEFAULT_PROVIDERS, PROVIDER_BASE_URLS
from model_harness.web import clients as clients_store
from model_harness.web import hosting_tiers
from model_harness.web import subscriber_limits
from model_harness.web.auth import is_operator

logger = logging.getLogger(__name__)

bp = Blueprint("settings", __name__)

#: Providers the Settings page can store a key for. OpenRouter has no
#: registered models yet — the key is stored ready for future routing.
_PROVIDER_META = {
    "kimi":       ("Kimi (Moonshot)", "KIMI_API_KEY"),
    "deepseek":   ("DeepSeek", "DEEPSEEK_API_KEY"),
    "glm":        ("GLM (Zhipu z.ai)", "GLM_API_KEY"),
    "qwen":       ("Qwen (Alibaba Bailian)", "BAILIAN_CODING_PLAN_API_KEY"),
    "minimax":    ("MiniMax", "MINIMAX_API_KEY"),
    "openrouter": ("OpenRouter", "OPENROUTER_API_KEY"),
}

#: Console links per provider, shown on the Settings cards: where a BYOK
#: customer gets an API key (``keys_url``) and — when the provider keeps
#: it on a separate page — manages their plan/billing (``plan_url``).
#: These are the providers' own consoles; customers sign up there with
#: their own account and paste the key into Settings. The Qwen URLs are
#: region-pinned to ap-southeast-1 (the international token-plan console).
_PROVIDER_LINKS = {
    "kimi": {
        "keys_url": "https://platform.kimi.com/console/api-keys",
        "plan_url": "https://www.kimi.com/code/console",
    },
    "deepseek": {
        "keys_url": "https://platform.deepseek.com/usage",
        "plan_url": "https://platform.deepseek.com/top_up",
    },
    "glm": {
        "keys_url": "https://z.ai/manage-apikey/coding-plan/personal/usage",
        "plan_url": "https://z.ai/manage-apikey/coding-plan/personal/my-plan",
    },
    "qwen": {
        "keys_url": ("https://modelstudio.console.alibabacloud.com"
                     "/ap-southeast-1?tab=plan#/efm/subscription/overview"),
        "plan_url": ("https://modelstudio.console.alibabacloud.com"
                     "/ap-southeast-1?tab=plan&commonbuy=1&orderType=buy"
                     "#/efm/subscription/token-plan/personal"),
    },
    "minimax": {
        "keys_url": "https://platform.minimax.io/console/personal-info",
        "plan_url": "https://platform.minimax.io/subscribe/token-plan",
    },
    "openrouter": {
        "keys_url": "https://openrouter.ai/keys",
        "plan_url": "https://openrouter.ai/credits",
    },
}

SUPPORTED_KEY_PROVIDERS = frozenset(_PROVIDER_META)


def _providers_payload() -> list[dict]:
    """Per-provider descriptor for the Settings page UI."""
    models_by_provider: dict[str, list[str]] = {}
    for cfg in DEFAULT_PROVIDERS:
        models_by_provider.setdefault(cfg.provider, []).append(cfg.model_id)
    out = []
    for provider, (name, env) in _PROVIDER_META.items():
        out.append({
            "id": provider,
            "name": name,
            "default_base_url": PROVIDER_BASE_URLS.get(provider, ""),
            "api_key_env": env,
            "models": models_by_provider.get(provider, []),
            "links": _PROVIDER_LINKS.get(provider, {}),
        })
    return out


def _require_clerk_user():
    """The Clerk user id, or a (response, 401) tuple when not signed in."""
    clerk_user_id = getattr(g, "clerk_user_id", None)
    if not clerk_user_id:
        return None, (jsonify({
            "ok": False,
            "error": "sign_in_required: provider keys need a signed-in account",
        }), 401)
    return clerk_user_id, None


@bp.route("/api/settings/keys")
def api_settings_keys_list():
    """The user's stored keys (masked) plus the supported provider list."""
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    return jsonify({
        "ok": True,
        "keys": clients_store.list_subscriber_keys(clerk_user_id),
        "providers": _providers_payload(),
    })


@bp.route("/api/settings/keys", methods=["POST"])
def api_settings_keys_save():
    """Store (or replace) the user's key for a provider, optional base URL."""
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    provider = str(body.get("provider") or "").strip().lower()
    api_key = str(body.get("api_key") or "").strip()
    base_url = str(body.get("base_url") or "").strip() or None
    if provider not in SUPPORTED_KEY_PROVIDERS:
        return jsonify({
            "ok": False,
            "error": f"unknown provider: {provider or '(missing)'}",
            "providers": sorted(SUPPORTED_KEY_PROVIDERS),
        }), 400
    if not api_key:
        return jsonify({"ok": False, "error": "api_key is required"}), 400
    if not clients_store.set_subscriber_key(
            clerk_user_id, provider, api_key, base_url):
        return jsonify({"ok": False, "error": "failed to store key"}), 500
    return jsonify({
        "ok": True,
        "keys": clients_store.list_subscriber_keys(clerk_user_id),
    })


@bp.route("/api/settings/keys/<provider>", methods=["DELETE"])
def api_settings_keys_delete(provider: str):
    """Remove the user's stored key for a provider."""
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    provider = provider.strip().lower()
    if provider not in SUPPORTED_KEY_PROVIDERS:
        return jsonify({
            "ok": False,
            "error": f"unknown provider: {provider}",
        }), 400
    clients_store.delete_subscriber_key(clerk_user_id, provider)
    return jsonify({
        "ok": True,
        "keys": clients_store.list_subscriber_keys(clerk_user_id),
    })


# ── Hosting tier toggles (operator-only, hosting plan §6) ─────────────────
# The tier catalog + validation live in hosting_tiers.py; the enabled
# switch persists in clients.db `tier_config`. Toggle-off is SOFT: running
# deployments on a disabled tier keep running and billing — the tier only
# disappears from new deploys, checkouts and upgrade targets. Every toggle
# is audited to deployment_events.

@bp.route("/api/settings/tiers")
def api_settings_tiers_list():
    """Tier descriptors for the deploy picker and the Settings toggles."""
    if not is_operator():
        return jsonify({"ok": False, "error": "operator role required."}), 403
    return jsonify({
        "ok": True,
        "tiers": hosting_tiers.picker_payload(
            clients_store.list_tier_config()),
    })


@bp.route("/api/settings/tiers", methods=["PATCH"])
def api_settings_tiers_patch():
    """Toggle a tier on/off: body ``{"tier": "...", "enabled": bool}``."""
    if not is_operator():
        return jsonify({"ok": False, "error": "operator role required."}), 403
    body = request.get_json(silent=True) or {}
    tier = str(body.get("tier") or "").strip().lower()
    if tier not in hosting_tiers.TIER_NAMES:
        return jsonify({
            "ok": False,
            "error": f"unknown tier '{tier or '(missing)'}': "
                     f"choose from {list(hosting_tiers.TIER_NAMES)}",
        }), 400
    enabled = bool(body.get("enabled"))
    before = clients_store.get_tier_config(tier)
    if not clients_store.set_tier_enabled(tier, enabled):
        return jsonify({"ok": False, "error": f"failed to update tier '{tier}'"}), 500
    clients_store.record_deployment_event(
        "tier_toggle",
        operator=getattr(g, "clerk_user_id", None) or "owner",
        reason="operator tier toggle",
        detail=json.dumps({
            "tier": tier,
            "enabled": {
                "old": bool(before["enabled"]) if before else None,
                "new": enabled,
            },
        }),
    )
    return jsonify({
        "ok": True,
        "tiers": hosting_tiers.picker_payload(
            clients_store.list_tier_config()),
    })


# ── Feature toggles (fleet telemetry / memory recall / review pass) ───
# Persisted to <DATA_DIR>/feature_flags.json and read at runtime by the
# relevant subsystems (fail-open, env/config as the fallback).

@bp.route("/api/settings/flags")
def api_settings_flags_list():
    if not is_operator():
        return jsonify({"ok": False, "error": "operator role required."}), 403
    return jsonify({"ok": True, "flags": feature_flags.read_flags()})


@bp.route("/api/settings/flags", methods=["PATCH"])
def api_settings_flags_patch():
    if not is_operator():
        return jsonify({"ok": False, "error": "operator role required."}), 403
    body = request.get_json(silent=True) or {}
    allowed = set(feature_flags.DEFAULT_FLAGS)
    for name, value in body.items():
        if name in allowed:
            feature_flags.set_flag(name, bool(value))
    return jsonify({"ok": True, "flags": feature_flags.read_flags()})


# ── Custom (business) domain (Plus/Pro) ───────────────────────────────
# Bring-your-own-domain: the customer points a hostname at their VM. One
# CNAME record; fly auto-issues the managed cert once DNS resolves. Tier-gated
# (Plus/Pro) because there is no infra cost — a premium signal, not a billed
# line item. Clerk Allowed-Origins must also list the domain (see
# docs/plan/custom-domains-2026-08-22.md).

_DOMAIN_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_BLOCKED_SUFFIXES = ("kucatoo.ai", "kucatoo.com", "fly.dev")


def _normalize_domain(raw) -> str | None:
    """Validate + lowercase a bare hostname; None when unusable/blocked.

    Deliberately strict: a scheme, port, path or userinfo means it is a URL,
    not a hostname — reject it (the UI asks for ``app.you.com`` only).
    """
    domain = (raw or "").strip().lower()
    if not domain or len(domain) > 253:
        return None
    if not _DOMAIN_RE.match(domain):
        return None
    if domain in _BLOCKED_SUFFIXES or domain.endswith(
            tuple("." + s for s in _BLOCKED_SUFFIXES)):
        return None
    return domain


def _domain_client(clerk_user_id: str) -> tuple[dict | None, str | None]:
    """The client row for a Clerk user, or a (None, error) tier gate."""
    row = clients_store.find_client(clerk_user_id)
    if row is None or not row.get("fly_app"):
        return None, "no provisioned site for this account yet"
    if subscriber_limits.tier_of(row) not in ("plus", "pro"):
        return None, "custom domains require the Plus or Pro plan"
    return row, None


def _domain_cname(row: dict) -> str:
    return f"{row['fly_app']}.fly.dev"


@bp.route("/api/settings/domain")
def api_settings_domain_get():
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    row, gate = _domain_client(clerk_user_id)
    if row is None:
        return jsonify({"ok": True, "allowed": False, "error": gate}), 200
    domain = row.get("custom_domain") or None
    status = row.get("custom_domain_status") or "none"
    records = {"cname": f"{domain}  →  {_domain_cname(row)}"} if domain else {}
    return jsonify({"ok": True, "allowed": True, "custom_domain": domain,
                    "status": status, "records": records}), 200


@bp.route("/api/settings/domain", methods=["POST"])
def api_settings_domain_set():
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    row, gate = _domain_client(clerk_user_id)
    if row is None:
        return jsonify({"ok": False, "error": gate}), 403
    body = request.get_json(silent=True) or {}
    domain = _normalize_domain(body.get("domain"))
    if not domain:
        return jsonify({"ok": False, "error": "invalid domain"}), 400
    identifier = row.get("stripe_customer_id") or row.get("clerk_user_id") or ""
    if clients_store.domain_in_use(domain, exclude_identifier=identifier):
        return jsonify({"ok": False, "error": "that domain is already in use"}), 409

    clients_store.update_client_deployment(
        identifier, custom_domain=domain, custom_domain_status="pending_cert")
    from model_harness.web import clerk_admin, fly_client, routes_fly
    client = routes_fly._fly_client()
    notes = []
    if client is not None:
        try:
            client.add_certificate(row["fly_app"], domain)
        except fly_client.FlyAPIError as exc:
            notes.append(f"cert request failed: {exc}")
    # Clerk Allowed-Origin (so the JS SDK accepts the hostname) — fail-open.
    origin_ok, origin_note = clerk_admin.add_allowed_origin(domain)
    if not origin_ok:
        notes.append(origin_note)
    return jsonify({"ok": True, "custom_domain": domain, "status": "pending_cert",
                    "records": {"cname": f"{domain}  →  {_domain_cname(row)}"},
                    "note": "; ".join(notes)}), 200


@bp.route("/api/settings/domain/verify", methods=["POST"])
def api_settings_domain_verify():
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    row, gate = _domain_client(clerk_user_id)
    if row is None:
        return jsonify({"ok": False, "error": gate}), 403
    domain = row.get("custom_domain")
    if not domain:
        return jsonify({"ok": False, "error": "no custom domain set"}), 400
    from model_harness.web import routes_fly
    client = routes_fly._fly_client()
    if client is None:
        return jsonify({"ok": True,
                        "status": row.get("custom_domain_status") or "pending_cert"}), 200
    cert = client.get_certificate(row["fly_app"], domain)
    active = bool(cert and cert.get("configured"))
    status = "active" if active else "pending_cert"
    if active:
        identifier = row.get("stripe_customer_id") or row.get("clerk_user_id") or ""
        clients_store.update_client_deployment(identifier, custom_domain_status="active")
    return jsonify({"ok": True, "status": status, "cert": cert}), 200


@bp.route("/api/settings/domain", methods=["DELETE"])
def api_settings_domain_delete():
    clerk_user_id, err = _require_clerk_user()
    if err:
        return err
    row, gate = _domain_client(clerk_user_id)
    if row is None:
        return jsonify({"ok": False, "error": gate}), 403
    domain = row.get("custom_domain")
    if domain:
        from model_harness.web import fly_client, routes_fly
        client = routes_fly._fly_client()
        if client is not None:
            try:
                client.delete_certificate(row["fly_app"], domain)
            except fly_client.FlyAPIError:
                pass  # best effort — the row clear is what matters
    identifier = row.get("stripe_customer_id") or row.get("clerk_user_id") or ""
    clients_store.clear_client_domain(identifier)
    return jsonify({"ok": True}), 200
