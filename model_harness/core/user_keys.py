"""
Request-scoped per-user provider API key overrides (BYOK).

Signed-in (Clerk) users can store their own provider keys in the clients
store (``web/clients.py``, ``subscriber_keys`` table). ``web/auth.py``
loads them into the contextvar below at the start of each request, so
``ProviderConfig.get_api_key()`` / ``get_api_base()`` transparently
resolve the user's key ahead of the operator's env keys for the duration
of that request — the same contextvar pattern as the guest scoped root
in ``tools/ported/common.py``.

The override map is ``{provider: {"api_key": str, "base_url": str|None}}``.
Because the mesh/agent adapter caches an OpenAI client per model, the
adapter caches must be bypassed while any override is active (see
``mesh/mesh.py`` and ``agents/base.py``) so one user's key never leaks
into another user's request via a cached client.
"""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Iterator, Optional

_OVERRIDES: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "user_key_overrides", default=None)


def set_user_key_overrides(overrides: Optional[dict]) -> None:
    """Set (or clear, with None/empty) this request's provider key map."""
    _OVERRIDES.set(dict(overrides) if overrides else None)


@contextmanager
def scoped_user_key_override(provider: str, override: dict) -> Iterator[None]:
    """Temporarily replace one provider slot, then restore the whole map.

    A fresh map prevents mutation of the request's existing overrides. The
    contextvar token restores the exact prior state on success or exception.
    """
    merged = dict(_OVERRIDES.get() or {})
    merged[provider] = dict(override)
    token = _OVERRIDES.set(merged)
    try:
        yield
    finally:
        _OVERRIDES.reset(token)


def get_user_key_override(provider: str) -> Optional[dict]:
    """The override entry for ``provider`` (``{"api_key", "base_url"}``) or None."""
    overrides = _OVERRIDES.get()
    if not overrides:
        return None
    return overrides.get(provider)


def user_key_overrides_active() -> bool:
    """True while any per-user key override is set for this request."""
    return bool(_OVERRIDES.get())


def clear_user_key_overrides() -> None:
    """Drop this request's overrides (called from auth teardown)."""
    _OVERRIDES.set(None)
