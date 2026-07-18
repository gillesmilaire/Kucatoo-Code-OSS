"""
HTTP routes for the Model Harness web app.

Two groups:

1. **Reused from Kucatoo-Kimi-Code** (verbatim pattern, rewired source):
   ``GET /``, ``GET /api/models``, ``POST /api/theme``, the save/file routes,
   and the ``/api/query`` SSE wrapper. The SSE *wire protocol* is kept
   identical so Kucatoo's ``app.js`` parser works unchanged.

2. **New capability endpoints** — one per subsystem, exposing the full
   feature set the plan calls for:
   ``/api/agents``, ``/api/tools``, ``/api/tools/execute``, ``/api/memory``,
   ``/api/skills``, ``/api/skills/execute``, ``/api/domains``,
   ``/api/domains/detect``, ``/api/workflows/*``, ``/api/permissions/respond``,
   ``/api/status``.

All harness access goes through the bridge in :mod:`model_harness.web.runtime`
(``run()`` for one-shot coroutines, ``stream()`` for async generators).
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_from_directory,
    session,
    stream_with_context,
)

from model_harness.agents.modes import AgentMode, parse_mode
from model_harness.core.interfaces import HarnessError, QueryResponse
from model_harness.web.permissions import DEFAULT_TIMEOUT_SEC, permission_manager
from model_harness.web.runtime import get_harness, run, stream
from model_harness.web.streaming import (
    SSE_HEADERS,
    jsonify_safe,
    json_dumps,
    sse_event,
)

logger = logging.getLogger(__name__)

# Project root (the harness project dir, i.e. the parent of model_harness/).
# Used only for the static favicon fallback; all generated-file locations
# (prompts/responses/data/logs) are resolved from env vars in app.py and
# read from app.config["STORAGE_PATHS"] at request time.
BASE_DIR = Path(__file__).resolve().parents[2]


# ──────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────

def _safe_filename(text: str, default: str = "item") -> str:
    """Reduce ``text`` to a filesystem-safe stub (alnum + underscore)."""
    import re
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return cleaned[:48] or default


def _error_response(exc: Exception, status: int = 500) -> Response:
    """Map an exception to a JSON error response using the harness contract."""
    if isinstance(exc, HarnessError):
        # HarnessError.to_dict() -> {"error": {code, message, phase}}
        return Response(
            json_dumps(exc.to_dict()),
            status=status,
            mimetype="application/json",
        )
    # AllProvidersExhaustedError and anything else: best-effort.
    payload = {"error": {"code": type(exc).__name__, "message": str(exc), "phase": "H0"}}
    return Response(json_dumps(payload), status=status, mimetype="application/json")


def _default_model_id(harness) -> str:
    """The model the UI selects on first load."""
    return getattr(harness.config, "default_model", None) or (
        harness.list_models()[0] if harness.list_models() else "kimi-k2.7-code"
    )


# Caps for /api/query image uploads: at most 4 images, at most 10 MB of
# base64 data-URL payload in total (measured on the encoded strings).
MAX_QUERY_IMAGES = 4
MAX_QUERY_IMAGE_BYTES = 10 * 1024 * 1024


def _validate_query_inputs(
    model_cfg,
    resolved_model: str,
    images: Any,
    reasoning_effort: Any,
    thinking: Any = None,
) -> str | None:
    """Validate images/reasoning_effort/thinking against the model.

    Returns:
        An error message string, or None when the inputs are acceptable.
    """
    if images is not None:
        if not isinstance(images, list) or not all(
            isinstance(i, str) for i in images
        ):
            return "images must be a list of base64 data-URL strings."
        if len(images) > MAX_QUERY_IMAGES:
            return f"At most {MAX_QUERY_IMAGES} images per query."
        total_bytes = sum(len(i.encode("utf-8")) for i in images)
        if total_bytes > MAX_QUERY_IMAGE_BYTES:
            return (
                f"Image payload too large: {total_bytes} bytes exceeds the "
                f"{MAX_QUERY_IMAGE_BYTES}-byte limit."
            )
        if images and model_cfg is not None and not model_cfg.supports_vision:
            return f"model '{resolved_model}' does not support image input"
    if reasoning_effort is not None:
        if model_cfg is not None and not getattr(
            model_cfg, "supports_reasoning_effort", False
        ):
            return f"model '{resolved_model}' does not support reasoning_effort"
        allowed = getattr(model_cfg, "reasoning_efforts", None) or []
        if allowed and reasoning_effort not in allowed:
            return (
                f"invalid reasoning_effort '{reasoning_effort}' for model "
                f"'{resolved_model}'. Allowed values: {allowed}"
            )
    if thinking is not None and model_cfg is not None and not getattr(
        model_cfg, "supports_thinking_toggle", False
    ):
        return f"model '{resolved_model}' does not support the thinking toggle"
    return None


# ──────────────────────────────────────────────────────────────────────
# Page + reused routes
# ──────────────────────────────────────────────────────────────────────

def register_routes(app: Flask) -> None:
    """Attach every route to ``app`` (called from app.py)."""

    @app.route("/")
    def index() -> str:
        session.setdefault("theme", "dark")
        theme = session.get("theme", "dark")
        harness = get_harness()
        # Cache-bust versions for static assets: each file's mtime, so any
        # edit forces browsers to re-fetch (Flask dev server sends no
        # cache-control headers, so the browser otherwise reuses stale assets).
        try:
            css_version = str(int((BASE_DIR / "static" / "css" / "style.css").stat().st_mtime))
            js_version = str(int((BASE_DIR / "static" / "js" / "app.js").stat().st_mtime))
        except Exception:
            css_version, js_version = "1", "1"
        return render_template(
            "index.html",
            theme=theme,
            default_model=_default_model_id(harness),
            port=app.config.get("PORT", 5000),
            css_version=css_version,
            js_version=js_version,
        )

    @app.route("/help")
    def help_page() -> str:
        """Static help page explaining Direct/Agent, Tools, Memory, etc."""
        theme = session.get("theme", "dark")
        try:
            css_version = str(int((BASE_DIR / "static" / "css" / "style.css").stat().st_mtime))
        except Exception:
            css_version = "1"
        return render_template("help.html", theme=theme, css_version=css_version)

    # ── Models ──────────────────────────────────────────────────────
    @app.route("/api/models")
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

    # ── Theme persistence (unchanged from Kucatoo) ──────────────────
    @app.route("/api/theme", methods=["POST"])
    def api_theme():
        body = request.get_json(silent=True) or {}
        theme = body.get("theme", "dark")
        if theme not in ("dark", "light"):
            theme = "dark"
        session["theme"] = theme
        return jsonify({"ok": True, "theme": theme})

    # ── Save prompt / response to disk ─────────────────────────────
    # Directories are configurable via env (DATA_DIR / PROMPTS_DIR /
    # RESPONSES_DIR); resolved at app startup and stored in app.config.
    storage = app.config.get("STORAGE_PATHS", {})
    prompts_dir = storage.get("prompts_dir")
    responses_dir = storage.get("responses_dir")

    @app.route("/api/save/prompt", methods=["POST"])
    def api_save_prompt():
        return _save_text(request, prompts_dir)

    @app.route("/api/save/response", methods=["POST"])
    def api_save_response():
        return _save_text(request, responses_dir)

    @app.route("/prompts/<path:filename>")
    def serve_prompt(filename):
        return send_from_directory(str(prompts_dir), filename)

    @app.route("/responses/<path:filename>")
    def serve_response(filename):
        return send_from_directory(str(responses_dir), filename)

    # ── Query (SSE) — the core integration point ───────────────────
    @app.route("/api/query", methods=["POST"])
    def api_query():
        body = request.get_json(silent=True) or {}
        prompt = (body.get("prompt") or "").strip()
        model_id = body.get("model")
        use_agent = bool(body.get("use_agent", False))
        agent_type = body.get("agent_type")  # react | planner | reflective
        tools = body.get("tools") or None
        temperature = body.get("temperature")
        session_id = body.get("session_id")
        # Agent operating mode: explore | plan | write_test. Absent/invalid
        # values fall back to EXPLORE (safest, read-only) via parse_mode.
        mode = parse_mode(body.get("mode"))
        # Per-request auto-confirm for write/execute tools. Default False:
        # confirmation-gated tools pause the run and ask the user via SSE
        # permission_request events.
        auto_confirm = bool(body.get("auto_confirm", False))
        # Optional multimodal + reasoning inputs.
        images = body.get("images") or None
        reasoning_effort = body.get("reasoning_effort") or None
        # Thinking toggle is a bool; None means "leave at provider default".
        thinking = body.get("thinking")
        if thinking is not None:
            thinking = bool(thinking)
        # Default 30 (not 15): multi-file/multi-part agent tasks need more
        # steps than a single Q&A. The UI exposes this as the "steps" input.
        max_steps = int(body.get("max_steps", 30))

        if not prompt:
            return Response(
                json_dumps({"event": "error", "data": "Prompt is required."}),
                status=400, mimetype="application/json",
            )

        harness = get_harness()
        if model_id and model_id not in harness.registry:
            return Response(
                json_dumps({"event": "error", "data": f"Unknown model: {model_id}"}),
                status=400, mimetype="application/json",
            )

        # Validate multimodal/reasoning inputs against the resolved model's
        # capabilities before any tokens are spent.
        resolved_model = model_id or _default_model_id(harness)
        model_cfg = harness.registry.get(resolved_model)
        validation_error = _validate_query_inputs(
            model_cfg, resolved_model, images, reasoning_effort, thinking
        )
        if validation_error is not None:
            return Response(
                json_dumps({"error": validation_error}),
                status=400, mimetype="application/json",
            )

        return Response(
            stream_with_context(
                _query_stream(
                    harness, prompt, model_id=model_id,
                    use_agent=use_agent, agent_type=agent_type,
                    tools=tools, temperature=temperature,
                    session_id=session_id, max_steps=max_steps,
                    mode=mode, auto_confirm=auto_confirm,
                    images=images, reasoning_effort=reasoning_effort,
                    thinking=thinking,
                )
            ),
            mimetype="text/event-stream",
            headers=SSE_HEADERS,
        )

    # ──────────────────────────────────────────────────────────────
    # New capability endpoints
    # ──────────────────────────────────────────────────────────────

    # ── Agents ──────────────────────────────────────────────────────
    @app.route("/api/agents")
    def api_agents():
        harness = get_harness()
        af = harness.agent_framework
        if af is None:
            return jsonify({"agents": [], "default": None})
        types = af.list_agent_types()
        return jsonify({"agents": types, "default": getattr(af, "default_agent_type", "reflective")})

    # ── Tools ───────────────────────────────────────────────────────
    @app.route("/api/tools")
    def api_tools():
        import dataclasses
        harness = get_harness()
        ts = harness.tool_system
        if ts is None:
            return jsonify({"tools": []})
        # ToolDefinition has no to_dict(); asdict is safe (all fields native).
        tools = [dataclasses.asdict(t) for t in ts.list_tools()]
        return jsonify({"tools": jsonify_safe(tools)})

    @app.route("/api/tools/execute", methods=["POST"])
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

    # ── Permissions (agent confirmation / question flow) ────────────
    @app.route("/api/permissions/respond", methods=["POST"])
    def api_permissions_respond():
        body = request.get_json(silent=True) or {}
        request_id = body.get("request_id")
        if not request_id:
            return _error_response(ValueError("'request_id' is required."), status=400)
        # Permission answers carry `approved`; question answers carry
        # `answer` (a string, or a list of strings when multi=True).
        if "approved" in body:
            payload = {"approved": bool(body.get("approved"))}
        elif "answer" in body:
            payload = {"answer": body.get("answer")}
        else:
            return _error_response(
                ValueError("'approved' or 'answer' is required."), status=400
            )
        if not permission_manager.respond(request_id, payload):
            return _error_response(
                ValueError(f"Unknown or expired request_id: {request_id}"),
                status=404,
            )
        return jsonify({"ok": True})

    # ── Memory ──────────────────────────────────────────────────────
    @app.route("/api/memory")
    def api_memory():
        harness = get_harness()
        ms = harness.memory_systems
        if ms is None:
            return jsonify({"items": []})
        query = request.args.get("query", "")
        top_k = int(request.args.get("top_k", "5"))

        async def _do():
            # facade.retrieve delegates to manager.recall
            return await ms.retrieve(query=query, top_k=top_k)

        try:
            items = run(_do())
            return jsonify({"items": jsonify_safe(items), "query": query})
        except Exception as exc:
            return _error_response(exc, status=500)

    @app.route("/api/memory/remember", methods=["POST"])
    def api_memory_remember():
        body = request.get_json(silent=True) or {}
        content = (body.get("content") or "").strip()
        importance = float(body.get("importance", 0.6))
        if not content:
            return _error_response(ValueError("'content' is required."), status=400)
        harness = get_harness()
        ms = harness.memory_systems
        if ms is None:
            return _error_response(RuntimeError("Memory system not wired."), status=503)

        async def _do():
            mm = getattr(ms, "manager", ms)
            return await mm.remember(
                content=content, importance=importance,
                session_id=body.get("session_id"),
            )

        try:
            item_id = run(_do())
            return jsonify({"ok": True, "id": item_id})
        except Exception as exc:
            return _error_response(exc, status=500)

    # ── Skills ──────────────────────────────────────────────────────
    @app.route("/api/skills")
    def api_skills():
        harness = get_harness()
        lib = harness.skill_library
        if lib is None:
            return jsonify({"skills": []})
        skills = lib.list_skills()
        return jsonify({"skills": jsonify_safe(skills)})

    @app.route("/api/skills/execute", methods=["POST"])
    def api_skills_execute():
        body = request.get_json(silent=True) or {}
        skill_id = body.get("skill_id") or body.get("id")
        params = body.get("params") or {}
        if not skill_id:
            return _error_response(ValueError("'skill_id' is required."), status=400)
        harness = get_harness()
        lib = harness.skill_library
        if lib is None:
            return _error_response(RuntimeError("Skill library not wired."), status=503)

        async def _do():
            return await lib.executor.execute(skill_id, params=params)

        try:
            result = run(_do())
            # SkillResult has to_dict
            d = result.to_dict() if hasattr(result, "to_dict") else result
            return jsonify(jsonify_safe(d))
        except Exception as exc:
            return _error_response(exc, status=500)

    # ── Domains ─────────────────────────────────────────────────────
    @app.route("/api/domains")
    def api_domains():
        harness = get_harness()
        dk = harness.domain_kit
        if dk is None:
            return jsonify({"domains": []})
        return jsonify({"domains": dk.list_domains()})

    @app.route("/api/domains/detect", methods=["POST"])
    def api_domains_detect():
        body = request.get_json(silent=True) or {}
        query = (body.get("query") or "").strip()
        if not query:
            return _error_response(ValueError("'query' is required."), status=400)
        harness = get_harness()
        dk = harness.domain_kit
        if dk is None:
            return _error_response(RuntimeError("Domain kit not wired."), status=503)

        async def _do():
            return await dk.detect_domain(query)

        try:
            domain = run(_do())
            return jsonify({"domain": domain})
        except Exception as exc:
            return _error_response(exc, status=500)

    # ── Workflows ───────────────────────────────────────────────────
    @app.route("/api/workflows/executions")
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
                out.append({
                    "execution_id": eid,
                    "status": ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status),
                    "workflow_id": getattr(ctx, "workflow_id", None),
                })
        return jsonify({"executions": out})

    @app.route("/api/workflows/approve", methods=["POST"])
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

    # ── Aggregate status (health, cost, capabilities) ───────────────
    @app.route("/api/status")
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

    # ── Guard subsystem introspection (no harness boot required) ──
    @app.route("/api/guards")
    def api_guards():
        from model_harness.guards import build_summary, get_guard_runtime
        rt = get_guard_runtime()
        return jsonify(jsonify_safe({
            "providers": [p.provider_id for p in rt.pipeline.providers],
            "breaker": rt.breaker.snapshot(),
            "incidents": build_summary(rt.incident_log.entries),
        }))

    # ── Favicon ─────────────────────────────────────────────────────
    @app.route("/favicon.ico")
    def favicon():
        icon = BASE_DIR / "static" / "favicon.ico"
        if icon.exists():
            return send_from_directory(str(BASE_DIR / "static"), "favicon.ico")
        return ("", 204)


# ──────────────────────────────────────────────────────────────────────
# Module-level streaming generators
# ──────────────────────────────────────────────────────────────────────

def _save_text(req, target_dir: Path) -> Response:
    body = req.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return Response(
            json_dumps({"ok": False, "error": "Empty content."}),
            status=400, mimetype="application/json",
        )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"{stamp}_{_safe_filename(text[:60])}.txt"
    path = target_dir / fname
    path.write_text(text, encoding="utf-8")
    return Response(
        json_dumps({"ok": True, "filename": fname, "path": str(path)}),
        mimetype="application/json",
    )


def _query_stream(
    harness,
    prompt: str,
    *,
    model_id: str | None,
    use_agent: bool,
    agent_type: str | None,
    tools: list[str] | None,
    temperature: float | None,
    session_id: str | None,
    max_steps: int,
    mode: AgentMode = AgentMode.WRITE_TEST,
    auto_confirm: bool = False,
    images: list[str] | None = None,
    reasoning_effort: str | None = None,
    thinking: bool | None = None,
):
    """Yield SSE lines for a query.

    Direct mode streams text deltas (``content`` events) from the provider
    mesh; Agent mode streams reasoning steps (``thought``/``tool_call``/
    ``step`` events) and a final ``content`` with the assembled output.
    Both end with a ``done`` event carrying token/elapsed stats.
    """
    import time

    started = time.time()

    if use_agent:
        agen = _agent_run_async(
            harness, prompt, model_id=model_id, agent_type=agent_type,
            tools=tools, max_steps=max_steps, mode=mode,
            auto_confirm=auto_confirm, images=images,
            reasoning_effort=reasoning_effort, thinking=thinking,
        )
    else:
        agen = _direct_stream_async(
            harness, prompt, model_id=model_id,
            temperature=temperature, session_id=session_id,
            images=images, reasoning_effort=reasoning_effort,
            thinking=thinking,
        )

    # Bridge the async generator to sync via the runtime, emitting SSE.
    # The inner generators (_direct_stream_async / _agent_run_async) own the
    # terminal ``done`` event with full stats. This wrapper only emits a
    # ``done`` fallback if they ended WITHOUT one (e.g. the bridge itself
    # failed), so we don't send a duplicate.
    saw_done = False
    try:
        for evt in stream(agen):
            if evt.startswith("data:") and '"done"' in evt:
                saw_done = True
            yield evt
    except Exception as exc:
        logger.exception("Query stream failed")
        yield sse_event("error", str(exc))
        return

    if not saw_done:
        elapsed = time.time() - started
        yield sse_event("done", {"elapsed": round(elapsed, 3)})


async def _direct_stream_async(
    harness, prompt, *, model_id, temperature, session_id,
    images=None, reasoning_effort=None, thinking=None,
):
    """Stream text deltas + a final done-with-stats event (direct mode)."""
    import time
    from model_harness.core.interfaces import QueryResponse

    started = time.time()
    collected: list[str] = []

    # query_stream yields str chunks; query_complete gives the QueryResponse
    # with usage. We stream deltas, then fetch usage via a complete call is
    # wasteful — instead stream, and use the mesh's _last_usage if present.
    mesh = harness.provider_mesh
    if mesh is None:
        raise HarnessError(
            code="NO_PROVIDER_MESH",
            message="No provider mesh is plugged in.",
            phase="H0",
        )

    try:
        async for chunk in harness.query_stream(
            prompt, model_id=model_id, temperature=temperature,
            images=images, reasoning_effort=reasoning_effort,
            thinking=thinking,
        ):
            if chunk:
                collected.append(chunk)
                yield sse_event("content", chunk)
    except HarnessError as exc:
        yield sse_event("error", exc.message)
        return
    except Exception as exc:
        yield sse_event("error", str(exc))
        return

    elapsed = time.time() - started
    # Usage: the mesh tracks the last successful call's usage on _last_usage.
    usage = getattr(mesh, "_last_usage", {}) or {}
    cost = getattr(mesh, "_last_cost", 0.0)
    model_used = getattr(mesh, "_last_successful_model", model_id or "")

    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)
    total_tokens = prompt_tokens + completion_tokens
    estimated = total_tokens == 0
    if estimated:
        # Fallback heuristic (same as Kucatoo): ~4 chars/token.
        completion_tokens = max(1, len("".join(collected)) // 4)
        prompt_tokens = max(1, len(prompt) // 4)
        total_tokens = prompt_tokens + completion_tokens

    yield sse_event("done", {
        "model_used": model_used,
        "cost_usd": cost,
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
        },
        "elapsed": round(elapsed, 3),
        "estimated": estimated,
    })


async def _agent_run_async(
    harness, prompt, *, model_id, agent_type, tools, max_steps,
    mode=AgentMode.WRITE_TEST, auto_confirm=False,
    images=None, reasoning_effort=None, thinking=None,
):
    """Stream agent steps, then emit the assembled output as a content event.

    Permission/question flow: when the agent hits a confirmation-gated tool
    (and ``auto_confirm`` is off) or a PLAN-mode agent calls ``ask_user``,
    the handler installed below creates a PermissionManager request, pushes
    an SSE ``permission_request``/``question`` event onto the stream queue,
    and waits for the user's response via ``asyncio.to_thread`` — the
    background asyncio loop is never blocked. Approval re-executes the tool
    confirmed; denial/timeout feeds "User denied <action>" back to the agent.

    The step iteration is pumped through an asyncio.Queue (rather than a
    plain ``async for``) so those mid-run SSE events can be yielded while
    the agent coroutine is parked waiting for the user.
    """
    import asyncio
    import time

    af = harness.agent_framework
    if af is None:
        raise HarnessError(
            code="NO_AGENT_FRAMEWORK",
            message="No agent framework is plugged in.",
            phase="H0",
        )

    started = time.time()
    agent = af.create_agent(
        agent_type=agent_type or getattr(af, "default_agent_type", "reflective"),
        model_id=model_id,
        max_steps=max_steps,
        mode=mode,
        auto_confirm_tools=auto_confirm,
        images=images,
        reasoning_effort=reasoning_effort,
        thinking=thinking,
    )

    # Merged stream queue: ("step", AgentStep) from the agent loop,
    # ("sse", str) from the permission/question handlers, ("error", exc)
    # and ("done", None) as terminal markers.
    q: asyncio.Queue = asyncio.Queue()

    if not auto_confirm:
        async def _confirmation_handler(tool_name, arguments):
            detail = jsonify_safe(arguments)
            request_id = permission_manager.create(
                kind="permission", action=tool_name, detail=detail,
            )
            q.put_nowait(("sse", sse_event("permission_request", {
                "request_id": request_id,
                "action": tool_name,
                "detail": detail,
            })))
            response = await asyncio.to_thread(
                permission_manager.wait, request_id, DEFAULT_TIMEOUT_SEC
            )
            return bool(response and response.get("approved"))

        agent.confirmation_handler = _confirmation_handler

    if mode == AgentMode.PLAN:
        async def _question_handler(question, choices, multi):
            request_id = permission_manager.create(
                kind="question", action="ask_user", detail=question,
                choices=choices, multi=multi,
            )
            q.put_nowait(("sse", sse_event("question", {
                "request_id": request_id,
                "text": question,
                "choices": choices,
                "multi": multi,
            })))
            response = await asyncio.to_thread(
                permission_manager.wait, request_id, DEFAULT_TIMEOUT_SEC
            )
            if response is None:
                return None
            return response.get("answer")

        agent.question_handler = _question_handler

    async def _pump() -> None:
        try:
            async for step in af.run_agent_streaming(agent, prompt):
                q.put_nowait(("step", step))
        except Exception as exc:
            q.put_nowait(("error", exc))
        finally:
            q.put_nowait(("done", None))

    pump_task = asyncio.ensure_future(_pump())

    final_output_parts: list[str] = []
    last_step: Any = None

    try:
        # Track which step+action we've already emitted a tool_call for. The
        # react agent yields the SAME step object twice (ACTING, then
        # OBSERVING) — without dedup we'd emit duplicate tool_call events.
        emitted_tool_calls: set[tuple] = set()
        while True:
            kind, payload = await q.get()
            if kind == "done":
                break
            if kind == "error":
                yield sse_event("error", str(payload))
                return
            if kind == "sse":
                yield payload
                continue
            step = payload
            last_step = step
            status = getattr(step, "status", None)
            status_val = status.value if hasattr(status, "value") else str(status)
            # AgentStep → events. Emit a thought/observation/step feed.
            sd = step.to_dict() if hasattr(step, "to_dict") else None
            if sd:
                yield sse_event("step", sd)
            if getattr(step, "thought", None):
                yield sse_event("thought", step.thought)
            # Only emit tool_call on the ACTING transition (first time we see
            # this step+action), never on the OBSERVING re-yield.
            if getattr(step, "action", None):
                key = (getattr(step, "step_number", None), step.action)
                if key not in emitted_tool_calls:
                    emitted_tool_calls.add(key)
                    yield sse_event("tool_call", {
                        "action": step.action,
                        "input": getattr(step, "action_input", None),
                    })
            # Observation only surfaces on the OBSERVING transition (when it's
            # actually been populated).
            if getattr(step, "observation", None) and status_val == "observing":
                yield sse_event("observation", step.observation)
            # Accumulate any output chunks.
            out = getattr(step, "output", None)
            if isinstance(out, str) and out:
                final_output_parts.append(out)
                yield sse_event("content", out)
    finally:
        if not pump_task.done():
            pump_task.cancel()

    # Build the aggregate result for stats (cost/tokens/model).
    elapsed = time.time() - started
    # Token usage accumulates on the agent's state as steps run.
    total_tokens = 0
    cost = 0.0
    model_used = model_id or getattr(agent, "model_id", "")
    state = getattr(agent, "state", None)
    if state is not None:
        total_tokens = getattr(state, "total_tokens", 0) or 0

    yield sse_event("done", {
        "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
        "model_used": model_used,
        "cost_usd": cost,
        "tokens": {"prompt": 0, "completion": 0, "total": total_tokens},
        "elapsed": round(elapsed, 3),
        "estimated": False,
    })
