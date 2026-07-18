#!/usr/bin/env python3
"""
Launch script for the Model Harness web app.

Run from the project root:

    python run_webapp.py

Then open http://localhost:5000 in a browser.

Environment (read from .env at the project root):
    PORT, HOST        — bind address (default 0.0.0.0:5000)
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

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))

    print(f" * Kucatoo-Code running on http://{host}:{port}")
    print(" * The harness will initialize on the first request (lazy).")
    # threaded=True is required for SSE: it lets other requests proceed
    # while a streaming response is open.
    app.run(host=host, port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
