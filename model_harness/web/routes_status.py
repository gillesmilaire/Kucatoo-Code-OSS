"""
Status/capability routes: model listing, aggregate status (health,
cost, capabilities), agents, tools (+ execution), and guard-subsystem
introspection.
"""

from __future__ import annotations

import logging

from flask import Blueprint, Response, jsonify, request

from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    get_harness,
)
from model_harness.web.runtime import run
from model_harness.web.streaming import json_dumps, jsonify_safe

logger = logging.getLogger(__name__)

bp = Blueprint("status", __name__)


# ── Models ──────────────────────────────────────────────────────────
@bp.route("/api/models")
def api_models():
    harness = get_harness()
    models = []
    for model_id, cfg in harness.registry.items():
        # ProviderConfig.to_dict() drops api_key/system_prompt and adds
        # has_api_key — safe to ship to the browser.
        entry = cfg.to_dict()
        entry["id"] = model_id
        models.append(entry)
    return jsonify({
        "models": models,
        "default": _default_model_id(harness),
    })


# ── Agents ──────────────────────────────────────────────────────────
@bp.route("/api/agents")
def api_agents():
    harness = get_harness()
    af = harness.agent_framework
    if af is None:
        return jsonify({"agents": [], "default": None})
    types = af.list_agent_types()
    return jsonify({"agents": types, "default": getattr(af, "default_agent_type", "reflective")})


# ── Tools ───────────────────────────────────────────────────────────
@bp.route("/api/tools")
def api_tools():
    import dataclasses
    harness = get_harness()
    ts = harness.tool_system
    if ts is None:
        return jsonify({"tools": []})
    # ToolDefinition has no to_dict(); asdict is safe (all fields native).
    tools = [dataclasses.asdict(t) for t in ts.list_tools()]
    return jsonify({"tools": jsonify_safe(tools)})


@bp.route("/api/tools/execute", methods=["POST"])
def api_tools_execute():
    body = request.get_json(silent=True) or {}
    name = body.get("name")
    args = body.get("args") or {}
    confirmed = bool(body.get("confirmed", False))
    if not name:
        return _error_response(ValueError("Tool 'name' is required."), status=400)
    harness = get_harness()
    ts = harness.tool_system
    if ts is None:
        return _error_response(RuntimeError("Tool system not wired."), status=503)

    # Confirmation gate: this is a plain JSON endpoint (no SSE channel
    # to ask through), so unconfirmed calls to confirmation-gated tools
    # are rejected up front with a 409 the client can react to.
    tool = ts.get_tool(name)
    if tool is None:
        return _error_response(ValueError(f"Unknown tool: {name}"), status=404)
    if tool.requires_confirmation and not confirmed:
        return Response(
            json_dumps({"error": "confirmation_required", "tool": name}),
            status=409, mimetype="application/json",
        )

    async def _do():
        result = await ts.execute_tool(name, confirm=confirmed, **args)
        # ToolExecutionResult.to_dict(); output is Any → sanitize.
        return result.to_dict()

    try:
        result = run(_do())
        return jsonify(jsonify_safe(result))
    except Exception as exc:
        return _error_response(exc, status=400)


# ── Aggregate status (health, cost, capabilities) ───────────────────
@bp.route("/api/status")
def api_status():
    harness = get_harness()
    mesh = harness.provider_mesh
    health = {}
    cost = {}
    try:
        if mesh is not None:
            health = mesh.health()
            cost = mesh.cost_tracker.get_cost_summary()
    except Exception as exc:
        logger.debug("status probe failed: %s", exc)
    return jsonify({
        "harness": jsonify_safe(harness.status()),
        "health": health,
        "cost": cost,
    })


# ── Guard subsystem introspection (no harness boot required) ────────
@bp.route("/api/guards")
def api_guards():
    from model_harness.guards import build_summary, get_guard_runtime
    rt = get_guard_runtime()
    return jsonify(jsonify_safe({
        "providers": [p.provider_id for p in rt.pipeline.providers],
        "breaker": rt.breaker.snapshot(),
        "incidents": build_summary(rt.incident_log.entries),
    }))


__all__ = ["bp"]
