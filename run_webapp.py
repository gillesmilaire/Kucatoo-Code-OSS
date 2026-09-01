#!/usr/bin/env python3
"""
Launch script for the Model Harness web app.

Run from the project root:

    python run_webapp.py

Then open http://localhost:5000 in a browser.

Environment (read from .env at the project root):
    PORT, HOST        — bind address (default 127.0.0.1:5000)
    KUCATOO_API_TOKEN — optional bearer token; when set, ALL /api/* routes
                        require it (Authorization: Bearer <token> or
                        ?token=<token>). Unset = no auth (local default).
                        Strongly recommended when HOST is not 127.0.0.1.
    KIMI_API_KEY,
    GLM_API_KEY,
    DEEPSEEK_API_KEY,
    DASHSCOPE_API_KEY,
    MOONSHOT_API_KEY,
    ZAI_API_KEY       — provider API keys
    FLASK_SECRET      — session signing key (random if unset)

The harness is built lazily on the first request (see
model_harness.web.runtime), so importing this module is cheap; the first
HTTP request triggers provider connections and the background loops.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# Ensure the project root is on sys.path so ``import model_harness`` works
# regardless of the current working directory.
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    # Local import so the sys.path tweak above takes effect first, and so
    # ``--help`` style invocations don't pay the import cost.
    from model_harness.web.app import app

    # Default to localhost-only. When binding beyond localhost, set
    # KUCATOO_API_TOKEN — the startup warning below fires if you don't (the check
    # never hard-fails; trusted-network setups are legitimate).
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))

    from model_harness.web.auth import warn_if_exposed
    warning = warn_if_exposed(host, app.config.get("KUCATOO_API_TOKEN"))
    if warning:
        logging.getLogger("run_webapp").warning(warning)
        print(f" *** {warning}")

    # Voice Chat (STS) WebSocket proxy on :5002 — dedicated asyncio server
    # (Werkzeug's WS layer intermittently sends frames Chrome rejects).
    from model_harness.web import voice_ws_server
    voice_ws_server.ensure_started(host=host)

    print(f" * Kucatoo-Code running on http://{host}:{port}")
    print(" * The harness will initialize on the first request (lazy).")
    if os.environ.get("ENVIRONMENT") == "production":
        # Production (fly.io): serve with waitress, a real WSGI server.
        # Its worker threads handle SSE streaming the same way the
        # threaded werkzeug dev server does locally.
        import waitress
        print(" * ENVIRONMENT=production — serving via waitress (8 threads)")
        waitress.serve(app, host=host, port=port, threads=8)
        return
    # threaded=True is required for SSE: it lets other requests proceed
    # while a streaming response is open.
    app.run(host=host, port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
