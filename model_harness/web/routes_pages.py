"""
Page routes and misc UI endpoints: ``/`` (index, with auth-token
injection), ``/help``, ``/vision``, ``/video``, theme persistence,
favicon.
"""

from __future__ import annotations

import logging
import os

from flask import (
    Blueprint,
    current_app,
    jsonify,
    render_template,
    request,
    send_from_directory,
    session,
)

from model_harness.web.auth import request_authenticated
from model_harness.web.routes_common import (
    BASE_DIR,
    _default_model_id,
    get_harness,
)

logger = logging.getLogger(__name__)

bp = Blueprint("pages", __name__)


def _static_version(filename: str) -> str:
    """Cache-bust version for a static asset: the file's mtime, so any
    edit forces browsers to re-fetch (Flask dev server sends no
    cache-control headers, so the browser otherwise reuses stale assets)."""
    try:
        return str(int((BASE_DIR / "static" / filename).stat().st_mtime))
    except Exception:
        return "1"


def _css_version() -> str:
    """Cache-bust for the stylesheet pair: newest mtime of style.css and
    mobile.css, so editing either one forces a re-fetch of both links."""
    try:
        return str(max(
            int((BASE_DIR / "static" / "css" / "style.css").stat().st_mtime),
            int((BASE_DIR / "static" / "css" / "mobile.css").stat().st_mtime),
        ))
    except Exception:
        return "1"


@bp.route("/")
def index() -> str:
    session.setdefault("theme", "dark")
    theme = session.get("theme", "dark")
    harness = get_harness()
    # Cache-bust versions for static assets: each file's mtime, so any
    # edit forces browsers to re-fetch (Flask dev server sends no
    # cache-control headers, so the browser otherwise reuses stale assets).
    try:
        css_version = _css_version()
        js_version = str(int((BASE_DIR / "static" / "js" / "app.js").stat().st_mtime))
        vc_version = str(int((BASE_DIR / "static" / "js" / "voice-commands.js").stat().st_mtime))
    except Exception:
        css_version, js_version, vc_version = "1", "1", "1"
    # Token auth state for the UI. The token itself is ONLY injected
    # into the page when this request already presented a valid one
    # (e.g. the user opened http://host:5000/?token=...); otherwise the
    # page renders a token input and the JS keeps it in localStorage.
    api_token = current_app.config.get("API_TOKEN")
    token_for_page = None
    if api_token and request_authenticated(api_token):
        token_for_page = api_token
    return render_template(
        "index.html",
        theme=theme,
        default_model=_default_model_id(harness),
        port=current_app.config.get("PORT", 5000),
        css_version=css_version,
        js_version=js_version,
        vc_version=vc_version,
        auth_required=bool(api_token),
        api_token=token_for_page,
        # Remote deployments (e.g. Fly): the :5001 supervisor doesn't exist
        # and 127.0.0.1 would mean the visitor's machine — hide the controls.
        remote_mode=os.environ.get("KUCATOO_REMOTE") == "1",
    )


@bp.route("/help")
def help_page() -> str:
    """Static help page explaining Direct/Agent, Tools, Memory, etc."""
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("help.html", theme=theme, css_version=css_version)


@bp.route("/vision")
def vision_page() -> str:
    """Vision page: Qwen text-to-image generation and image editing."""
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("vision.html", theme=theme, css_version=css_version)


@bp.route("/video")
def video_page() -> str:
    """Video page: MiniMax-H3 text/image-to-video generation."""
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("video.html", theme=theme, css_version=css_version)


# ── Theme persistence (unchanged from Kucatoo) ──────────────────────
@bp.route("/api/theme", methods=["POST"])
def api_theme():
    body = request.get_json(silent=True) or {}
    theme = body.get("theme", "dark")
    if theme not in ("dark", "light"):
        theme = "dark"
    session["theme"] = theme
    return jsonify({"ok": True, "theme": theme})


# ── Favicon ─────────────────────────────────────────────────────────
@bp.route("/favicon.ico")
def favicon():
    icon = BASE_DIR / "static" / "favicon.ico"
    if icon.exists():
        return send_from_directory(str(BASE_DIR / "static"), "favicon.ico")
    return ("", 204)


__all__ = ["bp"]
