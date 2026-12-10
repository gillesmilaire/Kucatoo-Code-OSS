"""Resolve provider credentials for tools and media calls.

Chat models resolve keys through ``ProviderConfig.get_api_key()``. Tools that
only have a provider slug use this module instead, with the same important
precedence: the signed-in customer's request-scoped BYOK key first, then the
server environment.

Tool calls normally run inside a Flask request, so the context installed by
``web/auth.py`` is live. Background work has no customer override and correctly
falls back to the environment. ``slot`` selects a distinct credential, notably
``dashscope`` for Qwen audio rather than Qwen's Bailian coding-plan key.
"""

from __future__ import annotations

import os
from typing import Optional

from model_harness.core import user_keys

PROVIDER_KEY_ENV: dict[str, tuple[str, ...]] = {
    "deepseek": ("DEEPSEEK_API_KEY",),
    "kimi": ("KIMI_API_KEY", "MOONSHOT_API_KEY"),
    "glm": ("GLM_API_KEY", "ZAI_API_KEY"),
    "minimax": ("MINIMAX_API_KEY",),
    "qwen": ("BAILIAN_CODING_PLAN_API_KEY",),
    "dashscope": ("DASHSCOPE_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "tavily": ("TAVILY_API_KEY",),
}

#: Optional endpoint overrides exchanged alongside each credential slot.
PROVIDER_BASE_URL_ENV: dict[str, str] = {
    "deepseek": "DEEPSEEK_BASE_URL",
    "kimi": "KIMI_BASE_URL",
    "glm": "GLM_BASE_URL",
    "minimax": "MINIMAX_BASE_URL",
    "qwen": "QWEN_BASE_URL",
    "dashscope": "DASHSCOPE_BASE_URL",
    "openrouter": "OPENROUTER_BASE_URL",
    "tavily": "TAVILY_BASE_URL",
}


def _override_key(slot: str) -> str:
    try:
        entry = user_keys.get_user_key_override(slot) or {}
    except Exception:
        return ""
    return str(entry.get("api_key") or "").strip()


def _env_key(slot: str) -> str:
    for name in PROVIDER_KEY_ENV.get(slot, ()):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def resolve_provider_key(provider: str, *, slot: Optional[str] = None) -> str:
    """Return the selected credential, or ``''`` when none is configured.

    A supplied slot is authoritative: Qwen audio must never borrow the
    separate Bailian coding-plan credential.
    """
    effective = (slot or provider or "").strip().lower()
    if not effective:
        return ""
    return _override_key(effective) or _env_key(effective)


def has_provider_key(provider: str, *, slot: Optional[str] = None) -> bool:
    return bool(resolve_provider_key(provider, slot=slot))


def provider_key_source(provider: str, *, slot: Optional[str] = None) -> str:
    """Return ``byok``, ``env`` or ``none`` without exposing the key."""
    effective = (slot or provider or "").strip().lower()
    if not effective:
        return "none"
    if _override_key(effective):
        return "byok"
    if _env_key(effective):
        return "env"
    return "none"


__all__ = [
    "PROVIDER_BASE_URL_ENV",
    "PROVIDER_KEY_ENV",
    "has_provider_key",
    "provider_key_source",
    "resolve_provider_key",
]
