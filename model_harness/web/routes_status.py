"""
Status/capability routes: model listing, aggregate status (health,
cost, capabilities), agents, tools (+ execution), and guard-subsystem
introspection.
"""

from __future__ import annotations

import logging

from flask import Blueprint, Response, current_app, jsonify, request

from model_harness.web import auth as web_auth
from model_harness.web import clients as clients_store
from model_harness.web import guests
from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    get_harness,
    self_workspace_denied,
)
from model_harness.web.runtime import run
from model_harness.web.streaming import json_dumps, jsonify_safe

logger = logging.getLogger(__name__)

bp = Blueprint("status", __name__)


# ── Models ──────────────────────────────────────────────────────────
@bp.route("/api/models")
def api_models():
    from flask import g

    harness = get_harness()
    models = []
    for model_id, cfg in harness.registry.items():
        # ProviderConfig.to_dict() drops api_key/system_prompt and adds
        # has_api_key — safe to ship to the browser.
        entry = cfg.to_dict()
        entry["id"] = model_id
        models.append(entry)
    default = _default_model_id(harness)
    if getattr(g, "user_role", None) == "guest":
        # Guests: cheapest tiers only (GUEST_MODELS env); guest default = first.
        allowed = guests.guest_models()
        models = [m for m in models if m["id"] in allowed]
        if allowed:
            default = allowed[0]
    return jsonify({
        "models": models,
        "default": default,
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

    # Bandwidth tool gate (subscribers): refuse heavy tools once the month's
    # egress allowance is spent — chat/inference stays open.
    clerk_user_id = getattr(g, "clerk_user_id", None)
    if clerk_user_id:
        row = clients_store.find_client(clerk_user_id)
        if row is not None and clients_store.has_active_subscription(clerk_user_id):
            from model_harness.web import subscriber_limits
            allowed, message = subscriber_limits.bandwidth_tool_gate(
                clerk_user_id, row)
            if not allowed:
                return _error_response(RuntimeError(message), status=402)

    # Self-workspace moat (role-gated, 2026-09-03): the operator keeps full
    # tool access on the app's own source; everyone else is denied outright
    # (checked before the async block so it surfaces as a clean 403).
    if self_workspace_denied():
        return _error_response(
            RuntimeError("This workspace is the application's own source code, "
                         "which is read-protected."), status=403)

    async def _do():
        result = await ts.execute_tool(name, confirm=confirmed, **args)
        # ToolExecutionResult.to_dict(); output is Any → sanitize.
        return result.to_dict()

    try:
        result = run(_do())
        return jsonify(jsonify_safe(result))
    except Exception as exc:
        return _error_response(exc, status=400)


# ── Auth introspection + guest token management ────────────────────────
# Guest management requires owner or token role; /api/auth/settings stays
# owner-only (it controls whether the token role exists at all).
@bp.route("/api/auth/me")
def api_auth_me():
    from flask import g, session

    role = getattr(g, "user_role", None)
    via = getattr(g, "auth_via", None)
    payload = {"ok": True, "role": role, "auth_via": via,
               "is_operator": web_auth.is_operator(),
               "token_enabled": web_auth.token_auth_enabled(
                   current_app.config.get("DATA_DIR_PATH"))}
    payload["trial"] = None
    if role == "owner":
        payload["email"] = (session.get("user") or {}).get("email")
    elif role == "guest":
        record = g.get("guest_record") or {}
        payload["guest"] = guests.usage(record.get("token", ""))
    elif (role == "token" and getattr(g, "auth_via", None) == "clerk"
            and clients_store.trial_limits_enabled()):
        clerk_user_id = getattr(g, "clerk_user_id", None)
        if clerk_user_id and not clients_store.has_active_subscription(
                clerk_user_id):
            payload["trial"] = clients_store.trial_status(clerk_user_id)
    if role == "token" and getattr(g, "auth_via", None) == "clerk":
        clerk_user_id = getattr(g, "clerk_user_id", None)
        if clerk_user_id and clients_store.has_active_subscription(
                clerk_user_id):
            from model_harness.web import subscriber_limits
            payload["subscriber"] = subscriber_limits.status(
                clerk_user_id, clients_store.find_client(clerk_user_id))
    return jsonify(payload)


@bp.route("/api/auth/settings", methods=["GET", "POST"])
def api_auth_settings():
    from flask import g

    if getattr(g, "user_role", None) != "owner":
        return jsonify({"ok": False, "error": "owner role required."}), 403
    data_dir = current_app.config.get("DATA_DIR_PATH")
    if request.method == "GET":
        return jsonify({"ok": True, "settings": {
            "token_enabled": web_auth.token_auth_enabled(data_dir)}})
    body = request.get_json(silent=True) or {}
    if "token_enabled" in body:
        web_auth.set_token_auth_enabled(bool(body["token_enabled"]), data_dir)
    return jsonify({"ok": True, "settings": {
        "token_enabled": web_auth.token_auth_enabled(data_dir)}})


@bp.route("/api/guests", methods=["GET", "POST"])
def api_guests():
    from flask import g

    # The KUCATOO_API_TOKEN role already carries full API power (incl. tool execution
    # and server controls), so guest management is owner OR token.
    if getattr(g, "user_role", None) not in ("owner", "token"):
        return jsonify({"ok": False, "error": "owner or token role required."}), 403
    if request.method == "GET":
        return jsonify({"ok": True, "guests": guests.list_all()})
    body = request.get_json(silent=True) or {}
    record = guests.create(
        str(body.get("label") or ""),
        days=body.get("days"),
        max_queries=body.get("max_queries"),
        max_tokens=body.get("max_tokens"),
    )
    link = request.host_url.rstrip("/") + "/?token=" + record["token"]
    return jsonify({"ok": True, "guest": record, "link": link})


@bp.route("/api/guests/<token>/revoke", methods=["POST"])
def api_guest_revoke(token):
    from flask import g

    if getattr(g, "user_role", None) not in ("owner", "token"):
        return jsonify({"ok": False, "error": "owner or token role required."}), 403
    revoked = guests.revoke(token)
    return jsonify({"ok": True, "revoked": revoked})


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
