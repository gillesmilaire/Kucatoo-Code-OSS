"""
Flask application factory for the Model Harness web app.

The app is constructed at import time; the harness itself is built lazily
on the first request (see :mod:`model_harness.web.runtime`).

Static assets and templates live at the project root (``static/`` and
``templates/``), which is two levels up from this file::

    <project>/
    ├── model_harness/web/app.py     <- here
    ├── static/                      <- ../../static
    └── templates/                   <- ../../templates

File generation locations
-------------------------
All directories where the app writes files are configurable via environment
variables, so the user can place generated data on any drive/path. Everything
is rooted at ``DATA_DIR`` unless explicitly overridden:

    DATA_DIR          Root for all generated files (default: <project>/data)
                      - harness subsystems (memory DBs, schedules, skills,
                        knowledge bases, user profiles) live under here
                      - prompts/responses/logs default to under here too
    PROMPTS_DIR       Saved user prompts  (default: <DATA_DIR>/prompts)
    RESPONSES_DIR     Saved model responses (default: <DATA_DIR>/responses)
    LOG_DIR           App log files (default: <DATA_DIR>/logs)

Paths may be absolute (``D:/myapp/data``, ``/var/lib/harness``) or relative
to the project root, and ``~`` is expanded to the user home. Works identically
on Windows and POSIX because all path handling goes through ``pathlib``.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from model_harness.web.auth import init_auth, warn_if_exposed
from model_harness.web.runtime import runtime
from model_harness.web.routes import register_routes

logger = logging.getLogger(__name__)

# Project root = the harness project dir (parent of model_harness/).
BASE_DIR = Path(__file__).resolve().parents[2]

# Load .env from the project root so the harness picks up provider keys.
# override=True: the keys in this project's .env MUST win over any same-named
# variable already present in the shell environment. Without this, a stale
# exported key (e.g. DEEPSEEK_API_KEY from a previous session) shadows the
# .env value because os.environ.get() sees the shell value first — which
# produces spurious "402 Insufficient Balance" errors even though the .env
# key has balance. (Same fix Kucatoo V1.09 applied for the same reason.)
load_dotenv(BASE_DIR / ".env", override=True)


def _resolve_path(raw: str | None, default: Path) -> Path:
    """Resolve a configurable path from an env var, OS-agnostic.

    - ``None``/empty → ``default``
    - ``~`` is expanded to the user home (``Path.expanduser()``)
    - Relative paths resolve against the project root (not cwd), so the
      location is stable regardless of where the app is launched from
    - Absolute paths (``D:/data``, ``/var/lib/harness``) are honored as-is

    Uses ``pathlib`` throughout, so ``/`` and ``\\`` separators both work on
    Windows; POSIX uses ``/`` natively.
    """
    if not raw or not raw.strip():
        return default
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    return p


def _resolve_storage_paths() -> dict[str, Path]:
    """Resolve all generated-file locations from env vars.

    Returns a dict with keys: data_dir, prompts_dir, responses_dir, log_dir.
    Each is created (parents=True) so downstream writers never hit missing
    directories. Honors DATA_DIR as the single root, with per-type overrides.
    """
    data_dir = _resolve_path(os.environ.get("DATA_DIR"), BASE_DIR / "data")
    prompts_dir = _resolve_path(
        os.environ.get("PROMPTS_DIR"), data_dir / "prompts"
    )
    responses_dir = _resolve_path(
        os.environ.get("RESPONSES_DIR"), data_dir / "responses"
    )
    log_dir = _resolve_path(os.environ.get("LOG_DIR"), data_dir / "logs")
    traces_dir = _resolve_path(
        os.environ.get("TRACES_DIR"), data_dir / "traces"
    )

    # Create them all (idempotent). parents=True so nested paths work.
    for p in (data_dir, prompts_dir, responses_dir, log_dir, traces_dir):
        p.mkdir(parents=True, exist_ok=True)

    return {
        "data_dir": data_dir,
        "prompts_dir": prompts_dir,
        "responses_dir": responses_dir,
        "log_dir": log_dir,
        "traces_dir": traces_dir,
    }


def create_app() -> Flask:
    """Build and configure the Flask app."""
    static_folder = str(BASE_DIR / "static")
    template_folder = str(BASE_DIR / "templates")

    app = Flask(
        __name__,
        static_folder=static_folder,
        template_folder=template_folder,
    )
    app.secret_key = os.environ.get("FLASK_SECRET", os.urandom(32).hex())

    # Fly.io's edge proxy terminates TLS and forwards plain HTTP with
    # ``X-Forwarded-Proto: https`` (one proxy hop). Trust that hop so
    # ``request.scheme`` / ``request.host_url`` produce https:// URLs. Without
    # this, the Stripe return_url is built as http:// and the hub's
    # return_url allow-list rejects it ("return_url must use https"), which
    # surfaces as a 502 on /api/billing/manage and /api/instances/create.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    app.config["PORT"] = int(os.environ.get("PORT", "5000"))
    app.config["HOST"] = os.environ.get("HOST", "127.0.0.1")

    # Resolve and expose all generated-file locations. Routes read these
    # from app.config instead of hardcoding paths.
    paths = _resolve_storage_paths()
    app.config["STORAGE_PATHS"] = paths
    # Also set DATA_DIR into the environment so the harness factory picks it
    # up as the root for subsystem storage (memory DBs, schedules, etc.).
    # The factory reads harness.config.data_dir; we set the env var so a
    # single DATA_DIR knob controls everything.
    os.environ.setdefault("HARNESS_DATA_DIR", str(paths["data_dir"]))
    app.config["DATA_DIR_PATH"] = paths["data_dir"]
    from model_harness.web import guests as _guests
    _guests.set_db_path(paths["data_dir"])

    # Session event log (§2.4, 2026-08-15): wire the shared session
    # stores to <DATA_DIR>/sessions so direct-chat history and the
    # agent resume-after-cap history survive restarts. Gated by
    # SESSION_LOG_ENABLED (default ON); fail-open throughout.
    from model_harness.web.sessions import init_session_stores
    app.config["SESSION_EVENT_LOG"] = init_session_stores(paths["data_dir"])

    logger.info(
        "Storage paths: data=%s prompts=%s responses=%s logs=%s",
        paths["data_dir"], paths["prompts_dir"],
        paths["responses_dir"], paths["log_dir"],
    )

    # Role-based auth: owner (Google OAuth, when configured), KUCATOO_API_TOKEN
    # bearer (toggleable convenience path), guest tokens (sandboxed trial).
    from model_harness.web.auth_google import init_google_auth
    init_google_auth(app)
    init_auth(app)

    # Warn loudly when the bind address exposes an unauthenticated API.
    # Not a hard failure — the user may be on a trusted network.
    warning = warn_if_exposed(
        app.config["HOST"], app.config.get("KUCATOO_API_TOKEN")
    )
    if warning:
        logger.warning(warning)

    # Register all routes (page + reused + new capability endpoints).
    register_routes(app)

    # Voice chat WebSocket: the browser connects DIRECTLY to the
    # dedicated asyncio proxy on :5002 (model_harness/web/
    # voice_ws_server.py). The old in-Flask flask-sock /ws/voice proxy
    # was removed 2026-08-15 (§4.3): Werkzeug's WS layer intermittently
    # sent frames Chrome rejects ("Invalid frame header"), and the
    # client has spoken to :5002 exclusively since that replacement.

    # Tear down the harness + background loop on interpreter exit.
    import atexit
    atexit.register(runtime.shutdown)

    return app


# Module-level app instance. ``from model_harness.web.app import app`` works.
app = create_app()
