"""
Optional Clerk authentication (full-stack), alongside the existing auth.

Enabled when a Clerk publishable key is configured
(``CLERK_PUBLISHABLE_KEY``, or the ``VITE_CLERK_PUBLISHABLE_KEY`` alias).
The frontend (static/js/clerk-auth.js) loads Clerk's browser SDK, signs the
user in, and sends the Clerk session JWT as ``Authorization: Bearer <jwt>``.
Here we verify that JWT against the instance's JWKS endpoint
(``https://<frontend-api>/.well-known/jwks.json``, RS256). A valid Clerk JWT
authenticates the request with the same privileges as the KUCATOO_API_TOKEN path.

Coexistence: Clerk never *denies* anything. When the presented bearer token
is not the KUCATOO_API_TOKEN and not a guest token, we try Clerk verification; on
any failure the request falls through to the existing logic (guest / deny /
friction-free local) unchanged. ``CLERK_SECRET_KEY`` is NOT needed — JWKS
verification only.

Offline safety: no network at import time; the JWKS document is fetched
lazily on the first Clerk-bearing request and cached with a TTL. Tests
monkeypatch :func:`_fetch_jwks`.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from typing import Optional

import jwt
import requests

logger = logging.getLogger(__name__)

#: How long a fetched JWKS document is reused before re-fetching.
JWKS_TTL_SECONDS = 3600

# Module-level JWKS cache: (domain, jwks_dict, fetched_at_epoch).
_jwks_cache: tuple[str, dict, float] | None = None


def publishable_key() -> Optional[str]:
    """The configured Clerk publishable key, or None when unset/blank."""
    for name in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY"):
        raw = os.environ.get(name)
        if raw and raw.strip():
            return raw.strip()
    return None


def clerk_enabled() -> bool:
    """True when a Clerk publishable key is configured."""
    return publishable_key() is not None


def require_signin() -> bool:
    """True when CLERK_REQUIRE_SIGNIN is truthy AND Clerk is configured.

    Opt-in enforcement: unauthenticated /api/* requests get 401 unless they
    carry a valid Clerk session JWT (or another configured credential), and
    the frontend shows the Clerk sign-in gate. Without this flag a configured
    Clerk key only ADDS an accepted credential — nothing is denied.
    """
    if not clerk_enabled():
        return False
    return os.environ.get("CLERK_REQUIRE_SIGNIN", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def clerk_domain(pk: Optional[str] = None) -> Optional[str]:
    """Derive the Clerk Frontend API domain from the publishable key.

    Mirrors the client snippet ``atob(pk.split('_')[2]).slice(0, -1)``:
    base64-decode the third ``_``-separated segment, drop the trailing
    ``$``. Returns None for malformed keys.
    """
    pk = pk if pk is not None else publishable_key()
    if not pk:
        return None
    parts = pk.split("_")
    if len(parts) < 3:
        return None
    segment = parts[2]
    # atob tolerates missing padding; urlsafe_b64decode does not.
    segment += "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment.encode("ascii")).decode("utf-8")
    except Exception:
        return None
    if decoded.endswith("$"):
        decoded = decoded[:-1]
    return decoded or None


def _fetch_jwks(domain: str) -> dict:
    """Fetch the instance's JWKS document. Raises on network/HTTP error —
    callers fail closed. (Monkeypatched in tests.)"""
    resp = requests.get(
        f"https://{domain}/.well-known/jwks.json", timeout=10
    )
    resp.raise_for_status()
    return resp.json()


def _get_jwks(domain: str) -> dict:
    """The JWKS document for ``domain``, from the TTL cache when fresh."""
    global _jwks_cache
    now = time.time()
    if _jwks_cache is not None:
        cached_domain, cached_jwks, fetched_at = _jwks_cache
        if cached_domain == domain and now - fetched_at < JWKS_TTL_SECONDS:
            return cached_jwks
    jwks = _fetch_jwks(domain)
    _jwks_cache = (domain, jwks, now)
    return jwks


def reset_cache() -> None:
    """Drop the cached JWKS (tests)."""
    global _jwks_cache
    _jwks_cache = None


def verify_token(token: str) -> bool:
    """True when ``token`` is a valid Clerk session JWT. Never raises."""
    return verify_token_claims(token) is not None


def verify_token_claims(token: str) -> dict | None:
    """The decoded claims of a valid Clerk session JWT, or None.

    Fail-closed throughout: malformed tokens, unreachable JWKS endpoints,
    unknown key ids and expired/wrong-issuer tokens all return None, and
    the request falls through to the existing auth logic. The claims carry
    ``sub`` (the Clerk user id) — used by the hosted trial limits.
    """
    logger.debug("Clerk verify_token: invoked (token length %d)", len(token or ""))
    domain = clerk_domain()
    if not domain:
        logger.warning("Clerk verify_token: no domain (publishable key missing?)")
        return None
    # Cheap shape check first: only JWT-shaped bearers (3 segments, RS256
    # header) ever trigger a JWKS fetch — keeps random tokens offline-safe.
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError:
        logger.warning("Clerk verify_token: bearer is not JWT-shaped")
        return None
    if header.get("alg") != "RS256" or not header.get("kid"):
        logger.warning("Clerk verify_token: unexpected header %s", header)
        return None
    try:
        jwks = _get_jwks(domain)
    except Exception:
        logger.warning("Clerk JWKS fetch failed for %s", domain, exc_info=True)
        return None
    key = None
    for jwk_dict in jwks.get("keys", []):
        if jwk_dict.get("kid") == header["kid"]:
            try:
                key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk_dict))
            except Exception:
                logger.debug("Clerk JWKS contained an unusable key", exc_info=True)
                return None
            break
    if key is None:
        logger.warning(
            "Clerk verify_token: kid %s not in JWKS for %s (keys: %s)",
            header["kid"], domain,
            [k.get("kid") for k in jwks.get("keys", [])])
        return None
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=["RS256"],
            issuer=f"https://{domain}",
            # Tolerate client/server clock skew: a token minted "now" by
            # Clerk has iat slightly ahead of a machine whose clock trails.
            leeway=60,
            options={"require": ["exp"]},
        )
    except jwt.InvalidTokenError as exc:
        logger.warning("Clerk token verification failed: %s", exc)
        return None
    logger.debug("Clerk verify_token: OK")
    return dict(claims)
