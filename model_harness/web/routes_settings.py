"""
Settings routes: per-user BYOK provider API keys (``/api/settings/keys``).

Signed-in Clerk users store their own provider keys (Settings page);
``web/auth.py`` loads them into the request-scoped override map
(``core/user_keys.py``) so ``ProviderConfig`` resolves the user's key for
the rest of the request. Full keys never leave the server — the GET
endpoint returns masked hints only.
"""

from __future__ import annotations

import logging

from flask import Blueprint, g, jsonify, request

from model_harness.core.config import DEFAULT_PROVIDERS, PROVIDER_BASE_URLS
from model_harness.web import clients as clients_store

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
