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

    logger.info(
        "Storage paths: data=%s prompts=%s responses=%s logs=%s",
        paths["data_dir"], paths["prompts_dir"],
        paths["responses_dir"], paths["log_dir"],
    )

    # Role-based auth: owner (Google OAuth, when configured), API_TOKEN
    # bearer (toggleable convenience path), guest tokens (sandboxed trial).
    from model_harness.web.auth_google import init_google_auth
    init_google_auth(app)
    init_auth(app)

    # Warn loudly when the bind address exposes an unauthenticated API.
    # Not a hard failure — the user may be on a trusted network.
    warning = warn_if_exposed(
        app.config["HOST"], app.config.get("API_TOKEN")
    )
    if warning:
        logger.warning(warning)

    # Register all routes (page + reused + new capability endpoints).
    register_routes(app)

    # WebSocket support (flask-sock) for the Voice Chat proxy route.
    # The browser can't set the Authorization header on a WS connection,
    # so /ws/voice is a local proxy that adds the DashScope key and relays
    # bidirectionally to the upstream Qwen Omni realtime endpoint.
    from flask_sock import Sock
    sock = Sock(app)

    @sock.route("/ws/voice")
    def voice_ws_proxy(ws):
        """Relay a browser WebSocket to Qwen Omni with the auth header added.

        Browsers can't set the Authorization header on WS, so this local
        endpoint adds the DashScope key and proxies bidirectionally. The
        browser connects to ws://host/ws/voice (no key needed in-page).
        """
        import asyncio
        import json as _json
        import os
        import threading

        import websockets

        key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
        if not key:
            try:
                ws.send(_json.dumps({"type": "error",
                                     "error": {"message": "DASHSCOPE_API_KEY not set"}}))
            except Exception:
                pass
            return

        upstream_url = ("wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"
                        "?model=qwen3-omni-flash-realtime")
        headers = {"Authorization": f"bearer {key}"}

        loop = asyncio.new_event_loop()
        upstream_ref = {}       # {"ws": upstream_conn, "ready": threading.Event}
        upstream_ready = threading.Event()
        pending = []            # messages received before upstream is ready

        async def relay():
            try:
                logger.info("Voice proxy: connecting to upstream %s", upstream_url)
                async with websockets.connect(
                    upstream_url, additional_headers=headers,
                    open_timeout=15, close_timeout=5,
                ) as upstream:
                    upstream_ref["ws"] = upstream
                    upstream_ready.set()
                    logger.info("Voice proxy: upstream connected, relaying")

                    # Flush any messages buffered before the upstream connected.
                    while pending:
                        await upstream.send(pending.pop(0))
                        logger.info("Voice proxy: flushed buffered msg")

                    # Upstream → browser: runs in the asyncio loop.
                    msg_count = 0
                    try:
                        async for msg in upstream:
                            msg_count += 1
                            if msg_count <= 3:
                                logger.info("Voice proxy: upstream→browser msg #%d: %s",
                                            msg_count, str(msg)[:120])
                            ws.send(msg)
                        logger.info("Voice proxy: upstream closed after %d msgs", msg_count)
                    except Exception as e:
                        logger.warning("Voice proxy: upstream relay error: %s", e)
                    finally:
                        upstream_ref.pop("ws", None)
            except Exception as exc:
                logger.warning("Voice proxy: upstream connect failed: %s", exc)
                try:
                    ws.send(_json.dumps({"type": "error",
                                         "error": {"message": str(exc)[:200]}}))
                except Exception:
                    pass

        # Browser → upstream: runs in a daemon thread (ws.receive blocks).
        def pump_browser_to_upstream():
            sent = 0
            try:
                while True:
                    msg = ws.receive()
                    if msg is None:
                        logger.info("Voice proxy: browser closed connection (sent %d msgs)", sent)
                        break
                    ups = upstream_ref.get("ws")
                    # websockets v16: check connection state via .state (not .closed)
                    is_open = ups is not None and getattr(ups, "state", None) is not None
                    if is_open:
                        asyncio.run_coroutine_threadsafe(ups.send(msg), loop)
                        sent += 1
                        if sent <= 3:
                            logger.info("Voice proxy: browser→upstream msg #%d: %s",
                                        sent, str(msg)[:120])
                    else:
                        # Upstream not connected yet — buffer for flushing.
                        pending.append(msg)
            except Exception as e:
                logger.warning("Voice proxy: browser pump error: %s", e)

        t = threading.Thread(target=pump_browser_to_upstream, daemon=True)
        t.start()

        try:
            loop.run_until_complete(relay())
        finally:
            loop.close()

    # Tear down the harness + background loop on interpreter exit.
    import atexit
    atexit.register(runtime.shutdown)

    return app


# Module-level app instance. ``from model_harness.web.app import app`` works.
app = create_app()
