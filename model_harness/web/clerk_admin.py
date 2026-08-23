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

import requests

logger = logging.getLogger(__name__)

CLERK_API = "https://api.clerk.com/v1"
_TIMEOUT = 10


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
