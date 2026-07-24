"""
Query routes: ``POST /api/query`` (SSE streaming) and the permission
rendezvous (``POST /api/permissions/respond``).

The SSE *wire protocol* is kept identical to Kucatoo's so ``app.js``
parses unchanged. Module-level generators bridge the async harness to
the sync SSE response via :mod:`model_harness.web.runtime`
(``stream()`` for async generators).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from flask import Blueprint, Response, jsonify, request, stream_with_context

from model_harness.agents.modes import AgentMode, parse_mode
from model_harness.core.interfaces import HarnessError
from model_harness.skilldag import enrich_with_skilldag, schedule_mining
from model_harness.web.permissions import DEFAULT_TIMEOUT_SEC, permission_manager
from model_harness.web.runtime import stream
from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    _record_history,
    get_harness,
)
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

logger = logging.getLogger(__name__)

bp = Blueprint("query", __name__)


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


# ── Query (SSE) — the core integration point ───────────────────────
@bp.route("/api/query", methods=["POST"])
def api_query():
    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    model_id = body.get("model")
    use_agent = bool(body.get("use_agent", False))
    agent_type = body.get("agent_type")  # react | planner | reflective
    tools = body.get("tools") or None
    temperature = body.get("temperature")
    session_id = body.get("session_id")
    # Agent operating mode: explore | plan | write_test | write_no_test.
    # Absent/invalid values fall back to EXPLORE (safest, read-only) via
    # parse_mode.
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


# ── Permissions (agent confirmation / question flow) ────────────────
@bp.route("/api/permissions/respond", methods=["POST"])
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


# ──────────────────────────────────────────────────────────────────────
# Module-level streaming generators
# ──────────────────────────────────────────────────────────────────────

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
        import asyncio

        # SkillDAG enrichment (optional sidecar, fail-open): inject
        # relevant skills as the system prompt for this direct query.
        skill_block = ""
        try:
            skill_block = await asyncio.to_thread(enrich_with_skilldag, prompt)
        except Exception:
            pass  # SkillDAG must never break the query path

        # Reasoning deltas must reach the client in REAL TIME — a thinking
        # model can stream seconds of reasoning before the first content
        # chunk, and the plain ``async for`` loop only regains control on
        # content-yielding chunks. So the query is pumped through an
        # asyncio.Queue: the adapter's on_reasoning callback (fired
        # synchronously from the stream reader) and content chunks both land
        # in the queue in arrival order, and this generator drains it.
        queue: asyncio.Queue = asyncio.Queue()

        def on_reasoning(text: str) -> None:
            queue.put_nowait(("reasoning", text))

        async def pump() -> None:
            try:
                extra = {"system_prompt": skill_block} if skill_block else {}
                async for chunk in harness.query_stream(
                    prompt, model_id=model_id, temperature=temperature,
                    images=images, reasoning_effort=reasoning_effort,
                    thinking=thinking, on_reasoning=on_reasoning,
                    **extra,
                ):
                    if chunk:
                        collected.append(chunk)
                        queue.put_nowait(("content", chunk))
            except HarnessError as exc:
                queue.put_nowait(("__error__", exc.message))
            except Exception as exc:
                queue.put_nowait(("__error__", str(exc)))
            finally:
                queue.put_nowait(None)  # sentinel: stream finished

        pump_task = asyncio.ensure_future(pump())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                kind, payload = item
                if kind == "__error__":
                    yield sse_event("error", payload)
                    return
                yield sse_event(kind, payload)
        finally:
            if not pump_task.done():
                pump_task.cancel()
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
    # Prompt-cache hits (OpenAI/Moonshot cached_tokens or DeepSeek
    # prompt_cache_hit_tokens — alternative spellings of one counter).
    cached_tokens = max(
        usage.get("cached_tokens", 0) or 0,
        usage.get("prompt_cache_hit_tokens", 0) or 0,
    )
    estimated = total_tokens == 0
    if estimated:
        # Fallback heuristic (same as Kucatoo): ~4 chars/token.
        completion_tokens = max(1, len("".join(collected)) // 4)
        prompt_tokens = max(1, len(prompt) // 4)
        total_tokens = prompt_tokens + completion_tokens

    # SkillDAG mining (optional sidecar, fail-open, fire-and-forget):
    # mine reusable skills from the finished exchange.
    try:
        schedule_mining(prompt, "".join(collected))
    except Exception:
        pass

    # Query history (fail-open): record the finished exchange.
    _record_history({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "mode": "direct",
        "model": model_used,
        "prompt": prompt,
        "response": "".join(collected),
        "elapsed": round(elapsed, 3),
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
        },
    })

    yield sse_event("done", {
        "model_used": model_used,
        "cost_usd": cost,
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
            "cached": cached_tokens,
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

    # SkillDAG mining (optional sidecar, fail-open, fire-and-forget):
    # mine reusable skills from the finished agent run.
    try:
        schedule_mining(prompt, "".join(final_output_parts))
    except Exception:
        pass

    # Query history (fail-open): record the finished run.
    _record_history({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "mode": "agent",
        "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
        "model": model_used,
        "prompt": prompt,
        "response": "".join(final_output_parts),
        "elapsed": round(elapsed, 3),
        "tokens": {"prompt": 0, "completion": 0, "total": total_tokens},
    })

    yield sse_event("done", {
        "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
        "model_used": model_used,
        "cost_usd": cost,
        "tokens": {"prompt": 0, "completion": 0, "total": total_tokens},
        "elapsed": round(elapsed, 3),
        "estimated": False,
    })


__all__ = [
    "bp",
    "MAX_QUERY_IMAGES",
    "MAX_QUERY_IMAGE_BYTES",
]
