"""
HTTP routes for the Model Harness web app — facade.

The route handlers live in per-domain blueprint modules:

- :mod:`model_harness.web.routes_query` — ``/api/query`` SSE streaming,
  the permission rendezvous, and the module-level stream generators
- :mod:`model_harness.web.routes_pages` — ``/``, ``/help``, ``/vision``,
  ``/video``, theme persistence, favicon
- :mod:`model_harness.web.routes_vision` — image generate/edit + gallery
- :mod:`model_harness.web.routes_video` — MiniMax-H3 video generation +
  video serving
- :mod:`model_harness.web.routes_status` — models, agents, tools,
  aggregate status/cost, guards
- :mod:`model_harness.web.routes_tool_examples` — runnable per-tool
  examples stored under ``<workspace>/Tools-Examples/``
- :mod:`model_harness.web.routes_skill_examples` — runnable per-skill
  examples stored under ``<workspace>/example-payloads/``
- :mod:`model_harness.web.routes_sites` — site registry run control,
  git-worktree staging (beta/prod promotion), backup runner
- :mod:`model_harness.web.routes_fly` — fly.io client-VM list/provision/
  destroy (flyctl wrapper)
- :mod:`model_harness.web.routes_memory` — memory recall/remember
- :mod:`model_harness.web.routes_skills` — skills + domains
- :mod:`model_harness.web.routes_workflows` — workflow executions +
  approvals
- :mod:`model_harness.web.routes_history` — query history + save/serve
  prompt/response files
- :mod:`model_harness.web.routes_server` — graceful server stop
- :mod:`model_harness.web.routes_workspaces` — workspace list/create/
  activate + per-workspace usage stats
- :mod:`model_harness.web.routes_files` — file explorer (browse/read/
  write/zip/backup/restore/upload/.gitignore)
- :mod:`model_harness.web.routes_drive` — "Backup to Drive": Google
  Drive OAuth (drive.file scope) + zip upload of Files-tab selections
- :mod:`model_harness.web.routes_feedback` — thumbs up/down response
  feedback collection (append-only JSONL)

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
    routes_audio,
    routes_billing,
    routes_feedback,
    routes_files,
    routes_fly,
    routes_history,
    routes_hosting,
    routes_memory,
    routes_pages,
    routes_query,
    routes_scheduler,
    routes_server,
    routes_settings,
    routes_skill_examples,
    routes_sites,
    routes_skills,
    routes_status,
    routes_stt,
    routes_tool_examples,
    routes_trace,
    routes_video,
    routes_vision,
    routes_workflows,
    routes_workspaces,
    routes_drive,
    routes_eval,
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
    # Agent traces (one JSON per run) under DATA_DIR/traces.
    routes_common.set_traces_dir(storage.get("traces_dir"))
    # Trace analysis routes need both trace dirs + data_dir for settings.
    routes_trace.set_trace_dirs(
        storage.get("traces_dir"),
        storage.get("responses_dir"),
        storage.get("data_dir"),
    )
    # Workspace persistence (active workspace + per-workspace stats) also
    # lives under DATA_DIR; module-level for the same reason as history.
    routes_workspaces.set_data_dir(storage.get("data_dir"))
    # Audio settings (<DATA_DIR>/audio_settings.json), same pattern.
    routes_audio.set_audio_data_dir(storage.get("data_dir"))
    # Drive backup token (<DATA_DIR>/drive_token.json), same pattern.
    routes_drive.set_data_dir(storage.get("data_dir"))
    # Clients store (<DATA_DIR>/clients.db) for the billing routes.
    routes_billing.set_data_dir(storage.get("data_dir"))
    # Response feedback (<DATA_DIR>/feedback.jsonl), same pattern.
    routes_feedback.set_data_dir(storage.get("data_dir"))

    app.register_blueprint(routes_pages.bp)
    from model_harness.web.auth_google import bp as auth_google_bp
    app.register_blueprint(auth_google_bp)
    app.register_blueprint(routes_vision.bp)
    app.register_blueprint(routes_video.bp)
    app.register_blueprint(routes_query.bp)
    app.register_blueprint(routes_status.bp)
    app.register_blueprint(routes_tool_examples.bp)
    app.register_blueprint(routes_memory.bp)
    app.register_blueprint(routes_stt.bp)
    app.register_blueprint(routes_audio.bp)
    app.register_blueprint(routes_skills.bp)
    app.register_blueprint(routes_skill_examples.bp)
    app.register_blueprint(routes_sites.bp)
    app.register_blueprint(routes_workflows.bp)
    app.register_blueprint(routes_scheduler.bp)
    app.register_blueprint(routes_eval.bp)
    app.register_blueprint(routes_workspaces.bp)
    app.register_blueprint(routes_files.bp)
    app.register_blueprint(routes_fly.bp)
    routes_drive.init_drive_auth(app)
    app.register_blueprint(routes_drive.bp)
    app.register_blueprint(routes_trace.bp)
    app.register_blueprint(routes_billing.bp)
    app.register_blueprint(routes_hosting.bp)
    app.register_blueprint(routes_feedback.bp)
    # The history blueprint is per-app: its save/serve routes close over
    # this app's storage dirs.
    app.register_blueprint(routes_history.create_blueprint(storage))
    app.register_blueprint(routes_server.bp)
    app.register_blueprint(routes_settings.bp)
