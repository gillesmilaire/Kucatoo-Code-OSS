"""
Google OAuth (OIDC) sign-in for the web app — the ``owner`` role.

Ported from the App-Deploy-Tool's proven pattern: no user database — the
operator's Google identity is verified and checked against the
``ALLOWED_EMAILS`` allowlist; sessions are Flask's signed cookies.

Routes:
  GET /auth/login    — gate page (Google button + token entry + guest note)
  GET /auth/google   — start the OIDC redirect
  GET /auth/callback — verify identity, allowlist, start the session
  GET /auth/logout   — clear the session

The gate page is intentionally self-contained (inline HTML): it must render
when the app itself is locked.
"""

from __future__ import annotations

import os

from authlib.integrations.flask_client import OAuth
from flask import (
    Blueprint, abort, redirect, render_template_string, session, url_for,
)

from model_harness.web.auth import oauth_configured

oauth = OAuth()
bp = Blueprint("auth_google", __name__)

GOOGLE_DISCOVERY = "https://accounts.google.com/.well-known/openid-configuration"

_GATE_HTML = """<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Kucatoo-Code — Sign in</title>
  <style>
    body { background:#000; color:#fff; font-family:system-ui,sans-serif;
           display:flex; min-height:100vh; align-items:center; justify-content:center; }
    .card { border:1px solid #555; border-radius:8px; padding:2rem; max-width:26rem;
            text-align:center; }
    h1 { font-size:1.3rem; color:#00ff7f; margin-top:0; }
    .btn { display:inline-block; margin:0.6rem 0.3rem 0; padding:0.55rem 1.1rem;
           border:1px solid #fff; border-radius:6px; color:#fff; text-decoration:none;
           font-weight:600; cursor:pointer; background:#1a1a1a; }
    .btn:hover { background:#1f1f1f; border-color:#00ff7f; }
    .or { color:#ccc; margin:1rem 0 0.4rem; font-size:0.85rem; }
    input { width:100%; padding:0.5rem; margin-top:0.4rem; background:#1e1e1e;
            border:1px solid #555; border-radius:4px; color:#f0f0f0; }
    .note { color:#ccc; font-size:0.8rem; margin-top:1.2rem; }
  </style>
</head>
<body>
  <div class="card">
    <h1>Kucatoo-Code</h1>
    {% if oauth %}
    <a class="btn" href="{{ url_for('auth_google.login_google') }}">Sign in with Google</a>
    <div class="or">— or —</div>
    {% endif %}
    <form method="get" action="/">
      <input name="token" placeholder="access token" autofocus
             autocomplete="off" aria-label="access token">
    </form>
    <p class="note">Owner token and guest links both work here. Lost? Ask the
    operator for a new link.</p>
  </div>
</body>
</html>"""


def init_google_auth(app) -> None:
    """Register Google OIDC on ``app`` (no-op when unconfigured)."""
    if not oauth_configured():
        return
    oauth.init_app(app)
    oauth.register(
        name="google",
        client_id=os.environ.get("GOOGLE_CLIENT_ID"),
        client_secret=os.environ.get("GOOGLE_CLIENT_SECRET"),
        server_metadata_url=GOOGLE_DISCOVERY,
        client_kwargs={"scope": "openid email profile"},
    )


def _allowed_emails() -> list[str]:
    return [
        e.strip().lower()
        for e in os.environ.get(
            "OPERATOR_ALLOWED_EMAILS",
            os.environ.get("ALLOWED_EMAILS", ""),
        ).split(",")
        if e.strip()
    ]


@bp.get("/auth/login")
def login():
    if session.get("user"):
        return redirect(url_for("pages.index"))
    return render_template_string(_GATE_HTML, oauth=oauth_configured())


@bp.get("/auth/google")
def login_google():
    if not oauth_configured():
        abort(404)
    return oauth.google.authorize_redirect(url_for("auth_google.callback", _external=True))


@bp.get("/auth/callback")
def callback():
    if not oauth_configured():
        abort(404)
    token = oauth.google.authorize_access_token()
    info = token.get("userinfo") or oauth.google.userinfo()
    email = (info.get("email") or "").lower()
    allowed = _allowed_emails()
    if allowed and email not in allowed:
        abort(403, description=f"{email} is not in ALLOWED_EMAILS")
    session["user"] = {
        "email": email,
        "name": info.get("name") or email,
        "picture": info.get("picture"),
    }
    return redirect(url_for("pages.index"))


@bp.get("/auth/logout")
def logout():
    session.clear()
    return redirect(url_for("auth_google.login"))
