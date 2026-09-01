"""
Role-based access control for the web app.

Roles:
  owner  — a signed-in Google account from ALLOWED_EMAILS (auth_google.py)
  token  — the convenience bearer token (``KUCATOO_API_TOKEN`` env), toggleable;
           also a verified Clerk session JWT (auth_clerk.py, optional)
  guest  — a guest token from the guests store (guests.py): sandboxed,
           rate-limited, expiring trial access
  none   — anything else (only possible once auth is configured)

**Local default stays friction-free**: with ``KUCATOO_API_TOKEN`` unset and OAuth
unconfigured, everything behaves as before (no authentication) — requests
resolve as ``owner`` so owner-only routes and UI stay usable locally. When either
is configured, ``/api/*`` requires a valid role; pages render a gate only
when Google OAuth is configured (auth_google.py) — token-only local use
keeps pages open so the in-app token field works.

Guest restrictions: prefixes in ``GUEST_BLOCKED_PREFIXES`` are refused with
403 ``guest_forbidden``; query/model/sandbox limits are enforced downstream
(routes_query, routes_status, ported/common via the contextvar set in
:func:`guest_scoped_root`).

Token comparison uses :func:`hmac.compare_digest` (constant time).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from pathlib import Path
from typing import Optional

from flask import Flask, g, jsonify, request, session

from model_harness.web import auth_clerk, guests

logger = logging.getLogger(__name__)

ROLE_OWNER = "owner"
ROLE_TOKEN = "token"
ROLE_GUEST = "guest"

#: API prefixes guests may not use (video/vision generation, fly.io VMs).
GUEST_BLOCKED_PREFIXES = ("/api/vision", "/api/video", "/api/fly/")

# Bind addresses considered local-only (no warning when auth is off).
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

_SETTINGS_NAME = "auth_settings.json"


# ── token (convenience) configuration ──────────────────────────────────

def configured_token() -> Optional[str]:
    """The token from the ``KUCATOO_API_TOKEN`` env var (``API_TOKEN`` is a
    deprecated fallback), or None when unset/blank."""
    raw = os.environ.get("KUCATOO_API_TOKEN", os.environ.get("API_TOKEN"))
    if raw and raw.strip():
        return raw.strip()
    return None


def _settings_path(data_dir) -> Path | None:
    if data_dir is None:
        data_dir = os.environ.get("DATA_DIR") or os.environ.get("HARNESS_DATA_DIR")
    return Path(data_dir) / _SETTINGS_NAME if data_dir else None


def _read_settings(data_dir) -> dict:
    path = _settings_path(data_dir)
    if path and path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def _write_settings(data_dir, data: dict) -> None:
    path = _settings_path(data_dir)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def token_auth_enabled(data_dir=None) -> bool:
    """Whether the convenience KUCATOO_API_TOKEN path is active.

    Boot default: ``AUTH_TOKEN_ENABLED`` env (default true). Runtime override:
    ``token_enabled`` in the auth settings file (owner-toggleable).
    """
    settings = _read_settings(data_dir)
    if "token_enabled" in settings:
        return bool(settings["token_enabled"])
    return os.environ.get("AUTH_TOKEN_ENABLED", "true").lower() not in ("0", "false", "off")


def set_token_auth_enabled(enabled: bool, data_dir=None) -> None:
    settings = _read_settings(data_dir)
    settings["token_enabled"] = bool(enabled)
    _write_settings(data_dir, settings)


# ── presented credentials ──────────────────────────────────────────────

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


# ── role resolution ────────────────────────────────────────────────────

def resolve_role(app: Flask) -> tuple[str | None, dict | None, dict | None]:
    """(role, guest_record, clerk_claims) for the current request.

    owner > token > guest. With no auth configured at all (fully local
    mode) every request resolves as owner — all routes are open anyway.
    guest_record is the guests-table row when role == "guest".
    clerk_claims is the decoded Clerk JWT claims (incl. ``sub``) when the
    presented credential was a Clerk session JWT — distinguishes a hosted
    Clerk user (trial-limitable) from the KUCATOO_API_TOKEN path.
    """
    if session.get("user"):
        return ROLE_OWNER, None, None
    presented = extract_token(
        request.headers.get("Authorization"),
        request.args.get("token"),
    )
    expected = app.config.get("KUCATOO_API_TOKEN")
    if expected and token_auth_enabled(app.config.get("DATA_DIR_PATH")) \
            and presented and token_matches(presented, expected):
        return ROLE_TOKEN, None, None
    record = guests.lookup(presented) if presented else None
    if record is not None:
        return ROLE_GUEST, record, None
    # Optional Clerk auth (auth_clerk.py): a valid Clerk session JWT gets
    # the same privileges as the KUCATOO_API_TOKEN path. Never denies — any failure
    # falls through to the existing logic below unchanged. The token comes
    # from the Authorization header, ?token=, or the first-party
    # __kucatoo_clerk cookie the frontend mirrors Clerk's cross-domain
    # __session cookie into (so a fresh page load can resolve the session).
    clerk_token = (presented
                   or (request.cookies.get("__kucatoo_clerk") or "").strip()
                   or None)
    claims = auth_clerk.verify_token_claims(clerk_token) if clerk_token else None
    if claims:
        return ROLE_TOKEN, None, claims
    if not any_auth_configured(app):
        return ROLE_OWNER, None, None
    return None, None, None


def oauth_configured() -> bool:
    """True when Google OAuth is set up (gate page + owner login available)."""
    return bool(os.environ.get("GOOGLE_CLIENT_ID"))


def operator_emails() -> set:
    """The operator allowlist (OPERATOR_ALLOWED_EMAILS, comma-separated, lowercase).

    The same allowlist that gates Google owner sign-in. For Clerk it must be
    explicitly non-empty before any Clerk user is treated as the operator.
    Falls back to the legacy ALLOWED_EMAILS name for backward compatibility."""
    return {
        e.strip().lower()
        for e in os.environ.get(
            "OPERATOR_ALLOWED_EMAILS",
            os.environ.get("ALLOWED_EMAILS", ""),
        ).split(",")
        if e.strip()
    }


def is_operator() -> bool:
    """True for the operator: Google owner, KUCATOO_API_TOKEN, or an allowlisted
    Clerk user (their Clerk email is in OPERATOR_ALLOWED_EMAILS).

    Safe outside a request context (returns False)."""
    try:
        role = getattr(g, "user_role", None)
        via = getattr(g, "auth_via", None)
        clerk_email = getattr(g, "clerk_email", None)
    except RuntimeError:
        return False
    if role == ROLE_OWNER:
        return True
    if role == ROLE_TOKEN and via != "clerk":
        return True
    if via == "clerk":
        emails = operator_emails()
        if emails:
            email = (clerk_email or "").strip().lower()
            return bool(email and email in emails)
        return False
    return False


def any_auth_configured(app: Flask) -> bool:
    return bool(app.config.get("KUCATOO_API_TOKEN")) or oauth_configured() \
        or auth_clerk.require_signin()


# ── guest sandbox root (request-scoped workspace) ─────────────────────

def guest_scoped_root(app: Flask, record: dict) -> None:
    """Point this request's workspace at the guest's sandbox directory."""
    from model_harness.tools.ported import common as ported_common

    root = ported_common.get_workspace_root() / "guests" / record["token"][:12]
    root.mkdir(parents=True, exist_ok=True)
    ported_common.set_scoped_root(root)


# ── app wiring ─────────────────────────────────────────────────────────

def init_auth(app: Flask) -> None:
    """Configure role-based auth on ``app`` and register the guards."""
    app.config["KUCATOO_API_TOKEN"] = configured_token()

    @app.before_request
    def _require_role():  # type: ignore[return-value]
        role, record, clerk_claims = resolve_role(app)
        g.user_role = role
        g.guest_record = record
        # How the request authenticated, for downstream policy (trial
        # limits apply to hosted Clerk users, not the KUCATOO_API_TOKEN path).
        g.auth_via = "clerk" if clerk_claims else role
        g.clerk_user_id = (clerk_claims or {}).get("sub")
        g.clerk_email = (clerk_claims or {}).get("email")
        if not g.clerk_email and g.clerk_user_id:
            # The session JWT may omit the ``email`` claim; resolve it from the
            # Clerk Backend API (secret key) via the always-present ``sub``.
            from model_harness.web import clerk_admin
            resolved = clerk_admin.get_user_email(g.clerk_user_id)
            if resolved:
                g.clerk_email = resolved

        # Bandwidth metering: accumulate this VM's egress against the
        # signed-in user's monthly bucket (throttled, fail-open). Only
        # meaningful on a single-tenant client VM; a no-op off-fly.
        if g.clerk_user_id:
            from model_harness.web import egress
            egress.sample_egress(g.clerk_user_id)

        # BYOK: load the signed-in user's own provider keys into the
        # request-scoped override map (core/user_keys.py) so
        # ProviderConfig.get_api_key()/get_api_base() resolve them for the
        # rest of this request. Cleared in teardown_request below.
        if g.clerk_user_id:
            from model_harness.core import user_keys
            from model_harness.web import clients as clients_store
            overrides = clients_store.get_subscriber_overrides(g.clerk_user_id)
            if overrides:
                user_keys.set_user_key_overrides(overrides)
                logger.debug(
                    "BYOK: loaded %d provider key override(s) for clerk user "
                    "%s: %s",
                    len(overrides), g.clerk_user_id, sorted(overrides),
                )

        if not request.path.startswith("/api/"):
            # Page gating: with Google OAuth configured, unauthenticated page
            # requests go to the gate (/auth/login) instead of the app —
            # except auth/static/favicon, which must stay reachable. With
            # only KUCATOO_API_TOKEN set (local convenience), pages stay open so the
            # in-app token field works — the historical behavior.
            # When Clerk enforces sign-in (CLERK_REQUIRE_SIGNIN), the in-app
            # Clerk gate owns the sign-in UX — never redirect to the Google
            # gate (Google keys may exist solely for the Drive backup flow).
            if (not oauth_configured() or auth_clerk.require_signin()
                    or role is not None):
                return None
            if (request.path.startswith("/auth/")
                    or request.path.startswith("/static/")
                    or request.path == "/favicon.ico"):
                return None
            from flask import redirect
            return redirect("/auth/login")

        # The Stripe webhook receiver can't sign in — it authenticates via
        # the Stripe-Signature header check inside the handler itself.
        if request.path == "/api/billing/webhook":
            return None

        # The Kucatoo-Pay provision hook is server-to-server: it carries the
        # shared HOSTING_HOOK_TOKEN bearer instead of a user credential.
        if request.path == "/api/hosting/hook":
            return None

        # The Drive OAuth connect/callback are browser navigations (Google
        # redirects), which can't carry a Bearer token. The callback's
        # protection is the OAuth state param; connect is harmless to start
        # (and routes_drive refuses a NEW connect once a token exists
        # unless the caller is authenticated — anti-hijack).
        if request.path in ("/api/drive/connect", "/api/drive/callback"):
            return None

        if not any_auth_configured(app):
            return None  # fully local setup — behave exactly as before
        if role is None:
            return jsonify({
                "ok": False,
                "error": (
                    "unauthorized: sign in, or present a valid token "
                    "(Authorization: Bearer <token> or ?token=<token>)"
                ),
            }), 401
        if role == ROLE_GUEST:
            for prefix in GUEST_BLOCKED_PREFIXES:
                if request.path.startswith(prefix):
                    return jsonify({
                        "ok": False,
                        "error": "guest_forbidden",
                        "detail": "Guest tokens do not include video or image generation.",
                    }), 403
            guest_scoped_root(app, record)
        return None

    @app.teardown_request
    def _clear_guest_scoped_root(exc):  # type: ignore[no-untyped-def]
        # guest_scoped_root() sets a contextvar on the serving thread. On a
        # thread-pooled server the thread is reused, so without this clear
        # the next request it serves would inherit the guest's sandbox.
        from model_harness.tools.ported import common as ported_common
        ported_common.set_scoped_root(None)
        # BYOK: drop the request's per-user provider key overrides (same
        # thread-reuse concern as the guest scoped root above).
        from model_harness.core import user_keys
        user_keys.clear_user_key_overrides()

    if app.config["KUCATOO_API_TOKEN"]:
        logger.info(
            "Auth configured: KUCATOO_API_TOKEN %s, Google OAuth %s — /api/* requires a role",
            "enabled" if token_auth_enabled() else "DISABLED",
            "configured" if oauth_configured() else "not configured",
        )
    else:
        logger.info(
            "API token authentication disabled (KUCATOO_API_TOKEN unset) — "
            "/api/* routes are open unless OAuth is configured"
        )


def warn_if_exposed(host: str, token: Optional[str]) -> Optional[str]:
    """A prominent warning when binding non-localhost with no token.

    Returns the warning message, or None when the setup is fine (localhost
    bind, or a token is configured). Never hard-fails: the user may be on a
    trusted network.
    """
    if token:
        return None
    if host in LOCAL_HOSTS:
        return None
    return (
        f"SECURITY WARNING: binding to {host} with KUCATOO_API_TOKEN unset — every "
        f"/api/* route (including /api/query, /api/tools/execute and "
        f"/api/server/stop) is reachable WITHOUT authentication from the "
        f"network. Set KUCATOO_API_TOKEN in .env, or bind HOST=127.0.0.1."
    )
