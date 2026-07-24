"""
Optional bearer-token authentication for the ``/api/*`` routes.

**Disabled by default.** When the ``API_TOKEN`` environment variable is
unset the app behaves exactly as before (no authentication) — the intended
local single-user setup stays friction-free. When ``API_TOKEN`` is set,
every ``/api/*`` route requires the token, presented either as::

    Authorization: Bearer <token>     (header)
    ?token=<token>                    (query parameter)

The query-parameter form exists for clients that cannot set headers — e.g.
SSE ``EventSource`` — and for opening the UI directly via
``http://<host>:<port>/?token=<token>``.

Pages (``/``, ``/help``, ``/vision``) and static assets intentionally stay
open so the UI can load and let the user enter the token; the token itself
is only injected into the page when the page request already carried a
valid token (see ``routes.index``).

Token comparison uses :func:`hmac.compare_digest` (constant time) so the
check does not leak the prefix length via timing.
"""

from __future__ import annotations

import hmac
import logging
import os
from typing import Optional

from flask import Flask, jsonify, request

logger = logging.getLogger(__name__)

# Bind addresses considered local-only (no warning when auth is off).
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def configured_token() -> Optional[str]:
    """The token from the ``API_TOKEN`` env var, or None when unset/blank."""
    raw = os.environ.get("API_TOKEN")
    if raw and raw.strip():
        return raw.strip()
    return None


def extract_token(
    auth_header: Optional[str],
    query_token: Optional[str],
) -> Optional[str]:
    """Pull the presented token from a Bearer header or ``?token=`` param."""
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    if query_token and query_token.strip():
        return query_token.strip()
    return None


def token_matches(provided: Optional[str], expected: str) -> bool:
    """Constant-time comparison of the presented token against ``expected``."""
    if not provided:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    )


def request_authenticated(expected: str) -> bool:
    """True when the current Flask request carries a valid token."""
    provided = extract_token(
        request.headers.get("Authorization"),
        request.args.get("token"),
    )
    return token_matches(provided, expected)


def init_auth(app: Flask) -> None:
    """Configure token auth on ``app`` and register the /api/* guard.

    Reads ``API_TOKEN`` from the environment (``.env`` is already loaded by
    the time :func:`model_harness.web.app.create_app` calls this) and stores
    it in ``app.config["API_TOKEN"]`` so tests can also set it directly.
    """
    app.config["API_TOKEN"] = configured_token()

    @app.before_request
    def _require_api_token():  # type: ignore[return-value]
        expected = app.config.get("API_TOKEN")
        if not expected:
            return None  # auth disabled — behave exactly as before
        if not request.path.startswith("/api/"):
            return None  # pages/static stay open so the UI can load
        if request_authenticated(expected):
            return None
        return jsonify({
            "ok": False,
            "error": (
                "unauthorized: a valid API token is required "
                "(Authorization: Bearer <token> or ?token=<token>)"
            ),
        }), 401

    if app.config["API_TOKEN"]:
        logger.info(
            "API token authentication ENABLED — all /api/* routes require "
            "the API_TOKEN bearer token"
        )
    else:
        logger.info(
            "API token authentication disabled (API_TOKEN unset) — "
            "/api/* routes are open"
        )


def warn_if_exposed(host: str, token: Optional[str]) -> Optional[str]:
    """A prominent warning when binding non-localhost with no token.

    Returns the warning message, or None when the setup is fine (localhost
    bind, or a token is configured). Never hard-fails: the user may be on
    a trusted network.
    """
    if token:
        return None
    if host in LOCAL_HOSTS:
        return None
    return (
        f"SECURITY WARNING: binding to {host} with API_TOKEN unset — every "
        f"/api/* route (including /api/query, /api/tools/execute and "
        f"/api/server/stop) is reachable WITHOUT authentication from the "
        f"network. Set API_TOKEN in .env, or bind HOST=127.0.0.1."
    )
