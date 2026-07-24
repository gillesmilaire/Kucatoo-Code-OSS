"""
HTTP routes for the Model Harness web app — facade.

The route handlers live in per-domain blueprint modules:

- :mod:`model_harness.web.routes_query` — ``/api/query`` SSE streaming,
  the permission rendezvous, and the module-level stream generators
- :mod:`model_harness.web.routes_pages` — ``/``, ``/help``, ``/vision``,
  theme persistence, favicon
- :mod:`model_harness.web.routes_vision` — image generate/edit + gallery
- :mod:`model_harness.web.routes_status` — models, agents, tools,
  aggregate status/cost, guards
- :mod:`model_harness.web.routes_memory` — memory recall/remember
- :mod:`model_harness.web.routes_skills` — skills + domains
- :mod:`model_harness.web.routes_workflows` — workflow executions +
  approvals
- :mod:`model_harness.web.routes_history` — query history + save/serve
  prompt/response files
- :mod:`model_harness.web.routes_server` — graceful server stop

Shared helpers (runtime access, error/JSON helpers, the history store)
live in :mod:`model_harness.web.routes_common`.

This module is the stable public surface: existing imports such as
``from model_harness.web.routes import register_routes`` keep working,
and tests monkeypatch ``model_harness.web.routes.get_harness`` — the
route modules resolve the harness through this attribute at call time
(see ``routes_common.get_harness``).

All harness access goes through the bridge in
:mod:`model_harness.web.runtime` (``run()`` for one-shot coroutines,
``stream()`` for async generators).
"""

from __future__ import annotations

import logging

from flask import Flask

# The canonical get_harness reference. Tests monkeypatch this attribute;
# routes_common.get_harness() resolves it here at call time.
from model_harness.web.runtime import get_harness, run, runtime, stream
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)
from model_harness.web import routes_common
from model_harness.web.routes_common import (
    BASE_DIR,
    _default_model_id,
    _error_response,
    _read_history,
    _record_history,
    _safe_filename,
    _save_text,
)
from model_harness.web.routes_query import (
    MAX_QUERY_IMAGE_BYTES,
    MAX_QUERY_IMAGES,
    _agent_run_async,
    _direct_stream_async,
    _query_stream,
    _validate_query_inputs,
)
from model_harness.web import (
    routes_history,
    routes_memory,
    routes_pages,
    routes_query,
    routes_server,
    routes_skills,
    routes_status,
    routes_vision,
    routes_workflows,
)

logger = logging.getLogger(__name__)

__all__ = [
    "register_routes",
    "get_harness",
    "run",
    "runtime",
    "stream",
    "BASE_DIR",
    "SSE_HEADERS",
    "json_dumps",
    "jsonify_safe",
    "sse_event",
    "MAX_QUERY_IMAGES",
    "MAX_QUERY_IMAGE_BYTES",
    # Back-compat re-exports (the pre-split module defined these here).
    "_agent_run_async",
    "_default_model_id",
    "_direct_stream_async",
    "_error_response",
    "_query_stream",
    "_read_history",
    "_record_history",
    "_safe_filename",
    "_save_text",
    "_validate_query_inputs",
]


def __getattr__(name: str):
    # Back-compat for module-level mutable state that moved to
    # routes_common during the blueprint split (reads only).
    if name == "_HISTORY_DIR":
        return routes_common._HISTORY_DIR
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def register_routes(app: Flask) -> None:
    """Attach every route to ``app`` (called from app.py)."""
    # Directories are configurable via env (DATA_DIR / PROMPTS_DIR /
    # RESPONSES_DIR); resolved at app startup and stored in app.config.
    storage = app.config.get("STORAGE_PATHS", {})
    # Query history lives under DATA_DIR (append-only JSONL). Module-level
    # because the SSE stream generators that record it run outside a
    # request context and cannot reach current_app.
    routes_common.set_history_dir(storage.get("data_dir"))

    app.register_blueprint(routes_pages.bp)
    app.register_blueprint(routes_vision.bp)
    app.register_blueprint(routes_query.bp)
    app.register_blueprint(routes_status.bp)
    app.register_blueprint(routes_memory.bp)
    app.register_blueprint(routes_skills.bp)
    app.register_blueprint(routes_workflows.bp)
    # The history blueprint is per-app: its save/serve routes close over
    # this app's storage dirs.
    app.register_blueprint(routes_history.create_blueprint(storage))
    app.register_blueprint(routes_server.bp)
