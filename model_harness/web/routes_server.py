"""
Server control routes: graceful in-process shutdown
(``POST /api/server/stop``). The standalone supervisor
(``server_manager.py``, port 5001) remains the fallback path that works
when this server is unresponsive.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify

from model_harness.web.runtime import runtime

logger = logging.getLogger(__name__)

bp = Blueprint("server", __name__)


@bp.route("/api/server/stop", methods=["POST"])
def api_server_stop():
    # Ack first, then shut down on a delayed thread so the response
    # can flush before the process exits. The standalone supervisor
    # (server_manager.py, port 5001) remains the path that works
    # when this server is unresponsive.
    import os
    import threading
    import time

    def _delayed_shutdown() -> None:
        time.sleep(0.5)
        try:
            runtime.shutdown()
        finally:
            os._exit(0)

    threading.Thread(target=_delayed_shutdown, daemon=True).start()
    return jsonify({"ok": True, "action": "stop", "detail": "shutting down"})


__all__ = ["bp"]
