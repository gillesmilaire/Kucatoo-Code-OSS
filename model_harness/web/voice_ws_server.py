"""Dedicated WebSocket proxy for Voice Chat (STS), listening on :5002.

Why this exists: the in-Flask /ws/voice route rides the Werkzeug dev
server's WebSocket support (flask-sock + simple-websocket), which
intermittently emits frames Chrome rejects with "Invalid frame header".
This standalone asyncio server uses the ``websockets`` library — already
a dependency and the same stack that has proven reliable for the upstream
DashScope connection — bypassing Werkzeug's WS layer entirely.

The browser connects to ``ws://<host>:5002/voice?model=<omni model>``;
the proxy adds the DashScope auth header and relays bidirectionally to
the Qwen Omni realtime endpoint. Started once from run_webapp.py in a
daemon thread; configure with VOICE_WS_HOST / VOICE_WS_PORT.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

UPSTREAM = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"
DEFAULT_MODEL = "qwen3-omni-flash-realtime"

_started = False

#: WS close code used when the client presents no valid credential
#: (4400-range = application-defined policy violation).
CLOSE_UNAUTHORIZED = 4401


def _ws_auth_required() -> bool:
    """True when any auth is configured.

    Mirrors ``auth.any_auth_configured(app)`` without needing the Flask app
    object: KUCATOO_API_TOKEN set, Google OAuth configured, or Clerk sign-in
    enforced. When nothing is configured (fully local dev) the proxy stays
    open, matching the HTTP side's behavior.
    """
    from model_harness.web import auth, auth_clerk
    return bool(auth.configured_token()) or auth.oauth_configured() \
        or auth_clerk.require_signin()


def _ws_credential_ok(token: str | None) -> bool:
    """Accept the configured KUCATOO_API_TOKEN or a valid Clerk session JWT."""
    from model_harness.web import auth, auth_clerk
    expected = auth.configured_token()
    if expected and auth.token_matches(token, expected):
        return True
    if token and auth_clerk.verify_token(token):
        return True
    return False


def _voice_of(msg) -> str | None:
    """Extract the voice from a session.update control message, if any.
    Cheap substring guard first: audio frames are large base64 JSON blobs."""
    if not isinstance(msg, str) or '"session.update"' not in msg:
        return None
    try:
        sess = json.loads(msg).get("session") or {}
        return sess.get("voice")
    except (ValueError, TypeError, AttributeError):
        return None


async def _handle(conn) -> None:
    """Relay one browser connection to one upstream connection."""
    import websockets

    path = ""
    try:
        path = conn.request.path or ""  # websockets >=12 ServerConnection
    except AttributeError:
        path = getattr(conn, "path", "") or ""
    query = parse_qs(urlparse(path).query)

    # Connect-time auth: the proxy spends the operator's upstream key, so
    # when any auth is configured the client must present a credential
    # (?token= — WS clients can't set headers). Reject before any upstream
    # connection is made.
    if _ws_auth_required():
        presented = (query.get("token") or [None])[0]
        if not _ws_credential_ok(presented):
            logger.warning(
                "Voice WS: rejected unauthenticated connection from %s",
                getattr(conn, "remote_address", "?"))
            await conn.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
            return

    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        await conn.send(json.dumps({
            "type": "error",
            "error": {"message": "DASHSCOPE_API_KEY not set"}}))
        await conn.close()
        return

    model = (query.get("model") or [DEFAULT_MODEL])[0]

    upstream_url = UPSTREAM + "?model=" + model
    try:
        async with websockets.connect(
            upstream_url,
            additional_headers={"Authorization": "bearer " + key},
            open_timeout=15, close_timeout=5,
        ) as upstream:
            logger.info("Voice WS: upstream connected (%s)", model)

            async def browser_to_upstream():
                async for msg in conn:
                    voice = _voice_of(msg)
                    if voice:
                        logger.info("Voice WS: session voice -> %s", voice)
                    await upstream.send(msg)

            async def upstream_to_browser():
                async for msg in upstream:
                    await conn.send(msg)

            tasks = [asyncio.ensure_future(browser_to_upstream()),
                     asyncio.ensure_future(upstream_to_browser())]
            _, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
    except Exception as exc:
        logger.warning("Voice WS: %s", exc)
        try:
            await conn.send(json.dumps({
                "type": "error", "error": {"message": str(exc)[:200]}}))
        except Exception:
            pass


def _run(host: str, port: int) -> None:
    import websockets

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def main() -> None:
        async with websockets.serve(_handle, host, port,
                                    max_size=10 * 1024 * 1024,
                                    ping_interval=20, ping_timeout=20):
            logger.info("Voice WS: listening on %s:%d", host, port)
            await asyncio.Future()  # serve forever

    try:
        loop.run_until_complete(main())
    except Exception:
        logger.exception("Voice WS: server died")


def ensure_started(host: str | None = None, port: int | None = None) -> None:
    """Start the voice WS proxy once, in a daemon thread."""
    global _started
    if _started:
        return
    _started = True
    host = host or os.environ.get("VOICE_WS_HOST") or \
        os.environ.get("HOST", "127.0.0.1")
    port = port or int(os.environ.get("VOICE_WS_PORT", "5002"))
    threading.Thread(target=_run, args=(host, port), daemon=True).start()
