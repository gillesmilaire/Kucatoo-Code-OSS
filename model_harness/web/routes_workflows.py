"""
Workflow routes: execution listing (``GET /api/workflows/executions``)
and human-in-the-loop step approval (``POST /api/workflows/approve``).
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import _error_response, get_harness
from model_harness.web.runtime import run

logger = logging.getLogger(__name__)

bp = Blueprint("workflows", __name__)


@bp.route("/api/workflows/executions")
def api_workflow_executions():
    harness = get_harness()
    ws = harness.workflow_scheduler
    if ws is None:
        return jsonify({"executions": []})
    executor = getattr(ws, "executor", None)
    if executor is None:
        return jsonify({"executions": []})
    exec_ids = executor.list_executions()
    out = []
    for eid in exec_ids:
        ctx = executor.get_execution(eid)
        if ctx is not None:
            entry = {
                "execution_id": eid,
                "status": ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status),
                "workflow_id": getattr(ctx, "workflow_id", None),
                "started_at": ctx.started_at.isoformat(timespec="seconds")
                    if getattr(ctx, "started_at", None) else None,
                "completed_at": ctx.completed_at.isoformat(timespec="seconds")
                    if getattr(ctx, "completed_at", None) else None,
            }
            # profile-optimize runs carry stamp/subject in their vars —
            # expose them so the Jobs page can link run -> artifacts.
            if entry["workflow_id"] == "profile-optimize":
                variables = getattr(ctx, "variables", {}) or {}
                entry["stamp"] = variables.get("stamp")
                entry["subject_model_id"] = variables.get("subject_model_id")
            out.append(entry)
    return jsonify({"executions": out})


@bp.route("/api/workflows/approve", methods=["POST"])
def api_workflow_approve():
    body = request.get_json(silent=True) or {}
    execution_id = body.get("execution_id")
    step_id = body.get("step_id")
    approved = bool(body.get("approved", True))
    user = body.get("user", "webui")
    if not execution_id or not step_id:
        return _error_response(ValueError("'execution_id' and 'step_id' required."), status=400)
    harness = get_harness()
    ws = harness.workflow_scheduler
    executor = getattr(ws, "executor", None) if ws else None
    if executor is None:
        return _error_response(RuntimeError("Workflow executor not wired."), status=503)

    async def _do():
        return await executor.approve_step(execution_id, step_id, approved, user)

    try:
        ok = run(_do())
        return jsonify({"ok": ok})
    except Exception as exc:
        return _error_response(exc, status=500)


__all__ = ["bp"]
