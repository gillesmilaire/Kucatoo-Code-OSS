"""Policy helpers for cross-provider failover.

Kept out of ``mesh/mesh.py`` because two different callers need the same
answers: the mesh (direct chat) and the agent path (which never touches the
mesh). Importing the mesh from the agent path would be a cycle; importing this
module is not.

Three questions, one per function:

1. Is failover switched on for this deployment? (:func:`failover_enabled`)
2. May this request fail over to OpenRouter? (:func:`openrouter_available`)
3. If it may, is the customer's key actually able to pay?
   (:func:`openrouter_funded`)

Question 3 is the one worth explaining. Owner decisions D1/D2a say: same model
via OpenRouter comes FIRST, but only with the customer's own funded key — we
never hold one. So "does this key have credit" is part of the ordering, not a
detail.

It is answered **from cache, never from a blocking network call**. A balance
lookup on the failure path would add a network round trip to the one moment the
user is already waiting on something broken, and the balance endpoints are
rate-limited by every provider. The balance poller runs on its own cadence (the
Status tab and the loop's cost advisement); failover reads whatever it last
wrote.

When there is no reading at all, the answer is **yes if a key is present**.
That is the optimistic direction, deliberately: a customer who supplied a key is
the one person entitled to the OpenRouter leg, and guessing "no funds" would
silently deny them the feature they configured. If the key really is empty, the
OpenRouter call fails fast, is classified, and the chain moves on to the
cross-vendor candidate — one wasted attempt, bounded by the chain limit.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

#: Kill switch. Beats the stored flag, like every other capability here.
KILL_ENV = "DISABLE_FAILOVER"
#: Boot default. Strictly "1", matching the other env knobs.
ENABLE_ENV = "KUCATOO_FAILOVER_ENABLED"

_PROVIDER = "openrouter"
_KEY_ENV = "OPENROUTER_API_KEY"


def failover_enabled() -> bool:
    """Whether cross-provider failover is armed. Never raises.

    Delegates to :func:`feature_flags.failover_enabled` so the env knobs and the
    kill switch keep the same precedence as every other capability here: kill
    switch → stored flag → env → default. Reading the raw flag instead would
    bypass both the default and ``DISABLE_FAILOVER``, which is how a "kill
    switch" quietly stops killing anything.
    """
    try:
        from model_harness import feature_flags

        effective, _source = feature_flags.failover_enabled()
        return bool(effective)
    except Exception:  # pragma: no cover - flags are optional here
        logger.warning("failover flag unavailable", exc_info=True)
        return False


def openrouter_key() -> str:
    """The OpenRouter key for THIS request: the signed-in user's own, else ours.

    The user override is what makes the OpenRouter leg BYOK. Falls back to the
    server env only so an operator can exercise the path locally; in production
    the standing decision is that no server key exists, so this returns "" and
    the leg is simply absent.
    """
    try:
        from model_harness.core import user_keys

        override = user_keys.get_user_key_override(_PROVIDER) or {}
        key = (override.get("api_key") or "").strip()
        if key:
            return key
    except Exception:  # pragma: no cover - user_keys is optional
        pass
    return (os.environ.get(_KEY_ENV) or "").strip()


def openrouter_has_key() -> bool:
    return bool(openrouter_key())


def _cached_balance(key: str) -> float | None:
    """Last known USD balance for this exact key, or None when never read."""
    try:
        from model_harness.core import balance

        entry = balance.cached_entry(_PROVIDER, key)
    except Exception:
        return None
    if not isinstance(entry, dict) or not entry.get("ok"):
        return None
    value = entry.get("usd_estimate")
    if value is None:
        value = entry.get("balance")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _cached_unavailable(key: str) -> bool:
    """Whether the provider explicitly reported this credential unavailable."""
    try:
        from model_harness.core import balance
        entry = balance.cached_entry(_PROVIDER, key)
    except Exception:
        return False
    return bool(
        isinstance(entry, dict) and entry.get("ok")
        and entry.get("available") is False
    )


def openrouter_funded(*, min_usd: float = 0.01) -> bool:
    """True when the OpenRouter leg may be attempted for this request.

    See the module docstring for why an unread balance resolves to True.
    """
    key = openrouter_key()
    if not key:
        return False
    if _cached_unavailable(key):
        logger.info("OpenRouter failover skipped: provider reports the account unavailable")
        return False
    cached = _cached_balance(key)
    if cached is None:
        return True
    if cached < min_usd:
        logger.info("OpenRouter failover skipped: balance %.4f below %.2f",
                    cached, min_usd)
        return False
    return True


def context_for_request(*, requires_tools: bool = False):
    """A ``substitutes.FailoverContext`` for the current request.

    Returns a disabled context on any problem, so a caller that has not set up
    a request still gets the pre-failover behaviour rather than an exception.
    """
    from model_harness.mesh import substitutes

    try:
        return substitutes.FailoverContext(
            enabled=failover_enabled(),
            openrouter_funded=openrouter_funded(),
            requires_tools=requires_tools,
        )
    except Exception:  # pragma: no cover - defensive
        logger.warning("failover context unavailable", exc_info=True)
        return substitutes.FailoverContext(enabled=False)
