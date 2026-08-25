"""Clerk Backend API — add a custom domain to the instance Allowed Origins.

The publishable key (``CLERK_PUBLISHABLE_KEY`` / ``VITE_...``) only signs the
user in; the **secret key** (``CLERK_SECRET_KEY``) authorizes backend-admin
calls such as updating Allowed Origins. This is what lets a customer hostname
(e.g. ``app.you.com``) pass Clerk's origin check — without it the Clerk JS SDK
refuses to run on that origin.

Fail-open by design: a missing key or an API error returns ``(False, reason)``
and never raises — the custom domain is still saved, and the reason is shown
so the operator can add the origin in the Clerk dashboard by hand.
"""

from __future__ import annotations

import logging
import os
import time

import requests

logger = logging.getLogger(__name__)

CLERK_API = "https://api.clerk.com/v1"
_TIMEOUT = 10

#: TTL cache for resolved user emails: clerk_user_id -> (expires_monotonic, email).
_email_cache: dict[str, tuple[float, str]] = {}
_EMAIL_TTL = 300.0  # 5 minutes


def secret_key() -> str | None:
    raw = os.environ.get("CLERK_SECRET_KEY")
    return raw.strip() if raw and raw.strip() else None


def _headers() -> dict:
    return {"Authorization": f"Bearer {secret_key()}"}


def current_allowed_origins() -> list[str]:
    """The instance's current allowed-origins list (raises on API error)."""
    resp = requests.get(f"{CLERK_API}/instance", headers=_headers(),
                        timeout=_TIMEOUT)
    resp.raise_for_status()
    return list((resp.json() or {}).get("allowed_origins") or [])


def add_allowed_origin(domain: str) -> tuple[bool, str]:
    """Add ``https://<domain>`` to the instance Allowed Origins (idempotent).

    Reads the current list, appends the origin if missing, and PATCHes it back
    (the endpoint replaces the whole list). Returns ``(ok, message)``.
    """
    domain = (domain or "").strip().lower()
    if not domain:
        return False, "empty domain"
    origin = f"https://{domain}"
    key = secret_key()
    if not key:
        return False, "CLERK_SECRET_KEY not set (add the origin in the Clerk dashboard)"
    try:
        current = current_allowed_origins()
        if origin in current:
            return True, ""
        current.append(origin)
        resp = requests.patch(
            f"{CLERK_API}/instance",
            json={"allowed_origins": current},
            headers=_headers(),
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        return True, ""
    except (requests.RequestException, ValueError) as exc:
        logger.warning("clerk admin add origin failed: %s", exc)
        return False, f"Clerk origin add failed ({exc}); add it in the dashboard"


def get_user_email(clerk_user_id: str) -> str | None:
    """The user's primary email from the Clerk Backend API, or None.

    The session JWT may omit the ``email`` claim, so this resolves it from the
    user id (the ``sub`` claim, which is always present) via ``GET /v1/users/{id}``
    using the secret key. Cached briefly; fail-open (None on any error).
    """
    clerk_user_id = (clerk_user_id or "").strip()
    if not clerk_user_id or not secret_key():
        return None
    now = time.monotonic()
    hit = _email_cache.get(clerk_user_id)
    if hit and hit[0] > now:
        return hit[1]
    try:
        resp = requests.get(
            f"{CLERK_API}/users/{clerk_user_id}", headers=_headers(),
            timeout=_TIMEOUT)
        resp.raise_for_status()
        data = resp.json() or {}
    except (requests.RequestException, ValueError) as exc:
        logger.warning("clerk get_user_email failed: %s", exc)
        return None
    primary = data.get("primary_email_address_id")
    emails = data.get("email_addresses") or []
    email = next(
        (e.get("email_address") for e in emails if e.get("id") == primary),
        None,
    )
    if not email and emails:
        email = emails[0].get("email_address")
    if email:
        _email_cache[clerk_user_id] = (now + _EMAIL_TTL, email)
    return email or None
