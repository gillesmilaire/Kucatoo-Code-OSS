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
import re
from datetime import datetime
from typing import Any

from flask import Blueprint, Response, g, has_request_context, jsonify, request, stream_with_context

from model_harness.agents.modes import AgentMode, parse_mode
from model_harness.core.interfaces import HarnessError
from model_harness.skilldag import enrich_with_skilldag, schedule_mining
from model_harness.web import clients as clients_store
from model_harness.web import guests
from model_harness.web.permissions import (
    DEFAULT_TIMEOUT_SEC,
    live_agent_runs,
    permission_manager,
)
from model_harness.web.memory_proposals import extract_memory_proposal
from model_harness.web.runtime import stream
from model_harness.web.sessions import get_agent_message_store, get_session_store
from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    _record_history,
    _record_trace,
    get_harness,
    self_workspace_active,
)
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

logger = logging.getLogger(__name__)

bp = Blueprint("query", __name__)

#: Models a hosted trial user may run on the operator's shared key.
TRIAL_MODELS = ["deepseek-v4-flash"]


def _trial_user_id() -> str | None:
    """The Clerk user id when this request is a capped hosted trial user.

    Active only when TRIAL_LIMITS_ENABLED is truthy AND the request
    authenticated via a Clerk session JWT (not the API_TOKEN path) AND the
    user has no active/trialing subscription row. None means uncapped.
    """
    if not clients_store.trial_limits_enabled():
        return None
    if getattr(g, "user_role", None) != "token":
        return None
    if getattr(g, "auth_via", None) != "clerk":
        return None
    clerk_user_id = getattr(g, "clerk_user_id", None)
    if not clerk_user_id:
        return None
    if clients_store.has_active_subscription(clerk_user_id):
        return None
    return clerk_user_id


# Plan mode output files: Plan-N.md in the workspace root, where N is
# one greater than the highest existing plan number (first file is
# Plan-0.md).
_PLAN_FILE_RE = re.compile(r"^Plan-(\d+)\.md$")


def _history_workspace() -> str:
    """Workspace tag for history entries: the active workspace's path
    relative to the workspaces root ("" when unknown). Fail-open — history
    recording must never break a query."""
    try:
        from model_harness.tools.ported import common as ported_common
        from model_harness.web.routes_workspaces import _workspace_rel
        return _workspace_rel(ported_common.get_workspace_root()) or ""
    except Exception:
        return ""


def _write_plan_file(content: str) -> str | None:
    """Write plan-mode output to the next ``Plan-N.md`` in the workspace
    root. Returns the file name written, or None on any filesystem error
    (fail-open — plan persistence must never break the run)."""
    from model_harness.tools.ported import common as ported_common

    try:
        root = ported_common.get_workspace_root()
        highest = -1
        for child in root.iterdir():
            m = _PLAN_FILE_RE.match(child.name)
            if m:
                highest = max(highest, int(m.group(1)))
        name = f"Plan-{highest + 1}.md"
        (root / name).write_text(content, encoding="utf-8")
        return name
    except OSError as e:
        logger.warning("Could not write plan file: %s", e)
        return None


async def _maybe_run_review(harness, agent) -> dict | None:
    """Independent post-run review pass (Argus §3.2) — observational only.

    Runs only when the pass is enabled (config ``review_pass_enabled``)
    AND the run terminated COMPLETED with ``stop_reason == "completed"``
    (a self-claimed success — blocked/failed/cap-hit runs are skipped).
    Records ``review_source`` on the run state either way ("independent"
    when the reviewer ran, "self" otherwise) so the trace shows whose
    completion claim the run carries. Fail-open: any reviewer failure is
    contained inside ``run_review``; an unexpected error here logs and
    returns None, never breaking the run. A "continue" verdict does NOT
    resume the run.
    """
    state = getattr(agent, "state", None)
    if state is None or not hasattr(state, "context"):
        return None
    cfg = getattr(harness, "config", None)
    enabled = bool(getattr(cfg, "review_pass_enabled", False))
    status = getattr(state, "status", None)
    status_val = status.value if hasattr(status, "value") else str(status)
    claimed_success = (
        status_val == "completed"
        and getattr(state, "stop_reason", None) == "completed"
    )
    if not (enabled and claimed_success):
        state.context["review_source"] = "self"
        return None
    try:
        from model_harness.agents.review import (
            resolve_review_model_id,
            run_review,
        )
        model_id = resolve_review_model_id(
            harness, override=getattr(cfg, "review_model_id", None)
        )
        if not model_id:
            state.context["review_source"] = "self"
            return None
        adapter = agent._get_adapter(model_id)
        result = await run_review(state, adapter, model_id=model_id)
        state.context["review"] = result
        state.context["review_source"] = "independent"
        return result
    except Exception:
        logger.warning("Review pass failed", exc_info=True)
        state.context["review_source"] = "self"
        return None


# Caps for /api/query image uploads: at most 4 images, at most 10 MB of
# base64 data-URL payload in total (measured on the encoded strings).
MAX_QUERY_IMAGES = 4
MAX_QUERY_IMAGE_BYTES = 10 * 1024 * 1024

# Caps for /api/query context files: at most 20 workspace-relative text
# files, 200 KB of raw content in total, 20 KB kept per file.
MAX_CONTEXT_FILES = 20
MAX_CONTEXT_TOTAL_BYTES = 200 * 1024
MAX_CONTEXT_FILE_CHARS = 20 * 1024


def _validate_context_files(context_files: Any) -> str | None:
    """Validate the ``context_files`` field (paths + traversal check).

    Returns an error message string, or None when acceptable.
    """
    if not isinstance(context_files, list) or not all(
        isinstance(p, str) for p in context_files
    ):
        return "context_files must be a list of workspace-relative paths."
    if len(context_files) > MAX_CONTEXT_FILES:
        return f"At most {MAX_CONTEXT_FILES} context files per query."
    from model_harness.tools.dtos import PathTraversalError
    from model_harness.tools.ported import common as ported_common
    for path in context_files:
        try:
            ported_common.resolve_path(path, "context_files")
        except PathTraversalError:
            return f"context file path escapes the workspace: {path}"
    return None


def _build_context_block(context_files: list[str]) -> str:
    """Read context files and build the ``=== Context files ===`` block.

    Binary/non-UTF-8 files and unreadable paths are skipped (validation
    already rejected traversal); each file is truncated and the total
    payload is capped. Fail-open: context files never break a query.
    """
    from model_harness.tools.ported import common as ported_common

    parts: list[str] = []
    total_bytes = 0
    for path in context_files:
        try:
            resolved = ported_common.resolve_path(path, "context_files")
            if not resolved.is_file():
                continue
            raw = resolved.read_bytes()
            if b"\x00" in raw[:8192]:
                continue  # binary file
            text = raw.decode("utf-8")
        except Exception:
            continue
        total_bytes += len(raw)
        if total_bytes > MAX_CONTEXT_TOTAL_BYTES:
            break
        if len(text) > MAX_CONTEXT_FILE_CHARS:
            text = (
                text[:MAX_CONTEXT_FILE_CHARS]
                + f"\n... (truncated, {len(text) - MAX_CONTEXT_FILE_CHARS} more chars)"
            )
        parts.append(f"{path}:\n{text}")
    if not parts:
        return ""
    return "=== Context files ===\n" + "\n\n".join(parts)


def _validate_query_inputs(
    model_cfg,
    resolved_model: str,
    images: Any,
    reasoning_effort: Any,
    thinking: Any = None,
    context_files: Any = None,
) -> str | None:
    """Validate images/reasoning_effort/thinking against the model.

    Returns:
        An error message string, or None when the inputs are acceptable.
    """
    if context_files is not None:
        context_error = _validate_context_files(context_files)
        if context_error is not None:
            return context_error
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
    # Self-reflection: when the workspace root is the app's own source tree
    # (the registered Kucatoo-Code project), every run is clamped to
    # EXPLORE (read-only) regardless of the requested mode, so an agent can
    # never modify the running app.
    if self_workspace_active():
        mode = AgentMode.EXPLORE
    # Per-request auto-confirm for write/execute tools. Default False:
    # confirmation-gated tools pause the run and ask the user via SSE
    # permission_request events.
    auto_confirm = bool(body.get("auto_confirm", False))
    # Optional multimodal + reasoning inputs.
    images = body.get("images") or None
    # Optional context files: workspace-relative text paths read
    # server-side and injected into the prompt (mirrors the images flow).
    context_files = body.get("context_files") or None
    reasoning_effort = body.get("reasoning_effort") or None
    # Thinking toggle is a bool; None means "leave at provider default".
    thinking = body.get("thinking")
    if thinking is not None:
        thinking = bool(thinking)
    # Per-request override for memory injection in direct mode; None means
    # "use HarnessConfig.direct_chat_memory_recall" (default ON).
    memory_recall = body.get("memory_recall")
    if memory_recall is not None:
        memory_recall = bool(memory_recall)
    # Default 60: multi-file/multi-part agent tasks need more steps than
    # a single Q&A, and 30 was hit often enough in practice to stall
    # longer runs. The UI exposes this as the "steps" input (max 60).
    # When the caller didn't choose a value, a model profile's
    # agent.max_steps (model_harness/core/profiles.py) may override the
    # default; an explicit request value always wins.
    max_steps = int(body.get("max_steps", 60))
    if "max_steps" not in body:
        from model_harness.core import profiles

        profile_steps = profiles.get_agent_max_steps(model_id)
        if profile_steps is not None:
            max_steps = profile_steps
    # Wall-clock budget for an agent run, in seconds. 0 = unlimited (the
    # default). The UI exposes this as the "time(s)" input.
    try:
        max_time_sec = float(body.get("max_time_sec", 0) or 0)
    except (TypeError, ValueError):
        max_time_sec = 0.0

    if not prompt:
        return Response(
            json_dumps({"event": "error", "data": "Prompt is required."}),
            status=400, mimetype="application/json",
        )

    # Guest role: model allowlist + quota gates before any tokens are spent.
    if getattr(g, "user_role", None) == "guest":
        record = g.get("guest_record") or {}
        allowed = guests.guest_models()
        if model_id and model_id not in allowed:
            return Response(
                json_dumps({"event": "error", "data":
                    "Guest tokens are limited to: " + ", ".join(allowed)}),
                status=400, mimetype="application/json",
            )
        if not model_id:
            model_id = allowed[0]
        if not guests.within_quota(record):
            return Response(
                json_dumps({"event": "error", "data": "quota_exceeded",
                            "usage": guests.usage(record.get("token", ""))}),
                status=429, mimetype="application/json",
            )
        guests.record_query(record["token"])

    # Hosted trial (env-gated): a signed-in Clerk user without an active
    # subscription is capped to the shared-key trial model and budget.
    trial_user = _trial_user_id()
    if trial_user:
        if model_id and model_id not in TRIAL_MODELS:
            # BYOK bypass: a trial user with their OWN key for the model's
            # provider runs on their quota, not the operator's shared key.
            own_key = False
            cfg = get_harness().registry.get(model_id)
            if cfg is not None:
                own_key = bool(clients_store.get_subscriber_key(
                    trial_user, cfg.provider))
            if not own_key:
                return Response(
                    json_dumps({"event": "error", "data":
                        "Trial accounts include DeepSeek V4 Flash — add your own "
                        "provider keys for other models (Settings page)."}),
                    status=400, mimetype="application/json",
                )
        if not model_id:
            model_id = TRIAL_MODELS[0]
        record = clients_store.trial_record(trial_user)
        if not clients_store.trial_within_limits(record):
            return Response(
                json_dumps({"event": "error", "data": "quota_exceeded",
                            "usage": clients_store.trial_status(trial_user)}),
                status=429, mimetype="application/json",
            )
        clients_store.record_trial_query(trial_user)
        # Stashed for the stream-done token accounting below.
        g.trial_user_id = trial_user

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
        model_cfg, resolved_model, images, reasoning_effort, thinking,
        context_files=context_files,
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
                max_time_sec=max_time_sec,
                mode=mode, auto_confirm=auto_confirm,
                images=images, reasoning_effort=reasoning_effort,
                thinking=thinking, memory_recall=memory_recall,
                context_files=context_files,
            )
        ),
        mimetype="text/event-stream",
        headers=SSE_HEADERS,
    )


def _stats_model_settings(harness, model_id, temperature, thinking):
    """Resolve (provider, effective temperature) for a stats record.

    Fail-open: a missing/unknown model yields (None, None). Effective
    temperature = per-call override, else the registry config temperature —
    or its ``temperature_thinking_disabled`` variant when thinking is
    explicitly off and that variant is set (the lock_temperature quirk).
    """
    cfg = None
    try:
        if model_id:
            cfg = harness.registry.get(model_id)
    except Exception:
        cfg = None
    provider = getattr(cfg, "provider", None)
    if temperature is not None:
        effective_temp = temperature
    elif cfg is not None:
        effective_temp = cfg.temperature
        disabled = getattr(cfg, "temperature_thinking_disabled", None)
        if thinking is False and disabled is not None:
            effective_temp = disabled
    else:
        effective_temp = None
    return provider, effective_temp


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


@bp.route("/api/agent/auto-approve", methods=["POST"])
def api_agent_auto_approve():
    """Flip ``auto_confirm_tools`` on a currently-running agent.

    The agent reads the attribute at every tool call, so toggling the
    UI checkbox mid-run takes effect on the next confirmation-gated
    call (write_file / execute_python). With no live run for the
    session there is nothing to flip — the checkbox then only feeds the
    next /api/query request body — so return 404.
    """
    body = request.get_json(silent=True) or {}
    session_id = body.get("session_id")
    enabled = bool(body.get("enabled", False))
    if not session_id:
        return _error_response(ValueError("'session_id' is required."), status=400)
    agent = live_agent_runs.get(session_id)
    if agent is None:
        return jsonify({"ok": False, "error": "no live agent run for session"}), 404
    agent.auto_confirm_tools = enabled
    return jsonify({"ok": True, "enabled": enabled})


@bp.route("/api/agent/instruct", methods=["POST"])
def api_agent_instruct():
    """Queue a user instruction into a currently-running agent.

    The agent drains ``pending_instructions`` at the start of every
    step (see ``BaseAgent._drain_pending_instructions``), so the text
    lands in the model's message history on the next THINK call.
    With no live run for the session there is nothing to queue into —
    return 404 like the auto-approve toggle does.
    """
    body = request.get_json(silent=True) or {}
    session_id = body.get("session_id")
    text = (body.get("text") or "").strip()
    if not session_id:
        return _error_response(ValueError("'session_id' is required."), status=400)
    if not text:
        return _error_response(ValueError("'text' is required."), status=400)
    agent = live_agent_runs.get(session_id)
    if agent is None:
        return jsonify({"ok": False, "error": "no live agent run for session"}), 404
    agent.pending_instructions.append(text)
    return jsonify({"ok": True, "queued": len(agent.pending_instructions)})


@bp.route("/api/agent/continue", methods=["POST"])
def api_agent_continue():
    """Resume an agent run that stopped at a cap (steps/tokens/time).

    The Continue button calls this. It looks up the message history
    persisted at the prior run's end (keyed by ``session_id``) and
    streams a fresh agent run seeded with that history, so the run keeps
    its context instead of starting over. Returns 404 when no resumable
    history exists for the session.
    """
    body = request.get_json(silent=True) or {}
    session_id = body.get("session_id")
    if not session_id:
        return _error_response(
            ValueError("'session_id' is required."), status=400
        )
    prior_messages = get_agent_message_store().load(session_id)
    if not prior_messages:
        return jsonify({
            "ok": False,
            "error": "no resumable agent history for this session",
        }), 404

    harness = get_harness()
    if harness is None or getattr(harness, "agent_framework", None) is None:
        return _error_response(
            RuntimeError("No agent framework plugged in."), status=500
        )

    # Reuse the normal query plumbing (same model/mode/tools/settings the
    # prior run used, read from the request), but seed the resumed agent
    # with the persisted message history. max_time_sec defaults to the
    # same value as a fresh run (0 = unlimited unless overridden).
    model_id = body.get("model")
    agent_type = body.get("agent_type")
    tools = body.get("tools") or None
    mode = parse_mode(body.get("mode"))
    if self_workspace_active():
        mode = AgentMode.EXPLORE
    auto_confirm = bool(body.get("auto_confirm", False))
    try:
        max_steps = int(body.get("max_steps", 60))
    except (TypeError, ValueError):
        max_steps = 60
    if "max_steps" not in body:
        # Same profile override rule as api_query: profile agent.max_steps
        # fills the default; an explicit request value always wins.
        from model_harness.core import profiles

        profile_steps = profiles.get_agent_max_steps(model_id)
        if profile_steps is not None:
            max_steps = profile_steps
    try:
        max_time_sec = float(body.get("max_time_sec", 0) or 0)
    except (TypeError, ValueError):
        max_time_sec = 0.0

    agen = _query_stream(
        harness, "(continued)", model_id=model_id, use_agent=True,
        agent_type=agent_type, tools=tools, temperature=None,
        session_id=session_id, max_steps=max_steps,
        max_time_sec=max_time_sec, mode=mode, auto_confirm=auto_confirm,
        prior_messages=prior_messages,
    )
    return Response(agen, mimetype="text/event-stream")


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
    max_time_sec: float = 0.0,
    mode: AgentMode = AgentMode.WRITE_TEST,
    auto_confirm: bool = False,
    images: list[str] | None = None,
    reasoning_effort: str | None = None,
    thinking: bool | None = None,
    memory_recall: bool | None = None,
    context_files: list[str] | None = None,
    prior_messages: list[dict] | None = None,
):
    """Yield SSE lines for a query.

    Direct mode streams text deltas (``content`` events) from the provider
    mesh; Agent mode streams reasoning steps (``thought``/``tool_call``/
    ``step`` events) and a final ``content`` with the assembled output.
    Both end with a ``done`` event carrying token/elapsed stats.
    """
    import time

    started = time.time()

    # Context files (validated already): read once, inject into both modes.
    context_block = ""
    if context_files:
        try:
            context_block = _build_context_block(context_files)
        except Exception:
            pass  # context files must never break the query path

    if use_agent:
        agen = _agent_run_async(
            harness, prompt, model_id=model_id, agent_type=agent_type,
            tools=tools, max_steps=max_steps, max_time_sec=max_time_sec,
            mode=mode,
            auto_confirm=auto_confirm, images=images,
            reasoning_effort=reasoning_effort, thinking=thinking,
            context_block=context_block, session_id=session_id,
            prior_messages=prior_messages,
        )
    else:
        agen = _direct_stream_async(
            harness, prompt, model_id=model_id,
            temperature=temperature, session_id=session_id,
            images=images, reasoning_effort=reasoning_effort,
            thinking=thinking, memory_recall=memory_recall,
            context_block=context_block,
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
    images=None, reasoning_effort=None, thinking=None, memory_recall=None,
    context_block="",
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

        cfg = getattr(harness, "config", None)
        history_on = bool(
            session_id
            and getattr(cfg, "direct_chat_history_enabled", True)
        )

        # Memory-write proposal (fail-open): an explicit "remember …"
        # intent short-circuits the model call entirely — the UI shows a
        # confirmation card; the turn is still recorded in the session so
        # a Dismiss keeps it as conversation context.
        if getattr(cfg, "direct_chat_memory_proposals", True):
            try:
                fact = extract_memory_proposal(prompt)
            except Exception:
                fact = None
            if fact:
                proposal_text = (
                    f'Proposed memory: "{fact}" — confirm with Remember, '
                    "or Dismiss to keep chatting."
                )
                yield sse_event("memory_proposal", {"fact": fact})
                yield sse_event("content", proposal_text)
                if history_on:
                    try:
                        get_session_store().append_turns(
                            session_id,
                            prompt,
                            proposal_text,
                            max_turns=getattr(
                                cfg, "direct_chat_history_max_turns", 20
                            ),
                        )
                    except Exception:
                        pass  # history must never break the query path
                elapsed = time.time() - started
                _record_history({
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "mode": "direct",
                    "model": model_id or "",
                    "workspace": _history_workspace(),
                    "prompt": prompt,
                    "response": proposal_text,
                    "elapsed": round(elapsed, 3),
                    "tokens": {"prompt": 0, "completion": 0, "total": 0},
                })
                yield sse_event("done", {
                    "model_used": model_id or "",
                    "cost_usd": 0.0,
                    "tokens": {"prompt": 0, "completion": 0, "total": 0,
                               "cached": 0},
                    "elapsed": round(elapsed, 3),
                    "estimated": True,
                })
                return

        # SkillDAG enrichment (optional sidecar, fail-open): inject
        # relevant skills as the system prompt for this direct query.
        skill_block = ""
        try:
            skill_block = await asyncio.to_thread(enrich_with_skilldag, prompt)
        except Exception:
            pass  # SkillDAG must never break the query path

        # Memory recall (fail-open): inject relevant stored memories so
        # direct-mode chat can use facts from the Memory tab. Gated by
        # HarnessConfig.direct_chat_memory_recall (default ON); a
        # per-request ``memory_recall`` body flag overrides the config.
        memory_block = ""
        recall_on = memory_recall
        if recall_on is None:
            recall_on = getattr(
                getattr(harness, "config", None),
                "direct_chat_memory_recall",
                True,
            )
        if recall_on:
            try:
                ms = getattr(harness, "memory_systems", None)
                if ms is not None:
                    # 10s recall cap: a cold embedding engine (torch
                    # import + model load, up to ~90s on the first query
                    # after a restart — 2026-08-15 incident) must not
                    # stall the first token; the recall is skipped and
                    # the query proceeds without memory (fail-open).
                    import asyncio as _aio

                    items = await _aio.wait_for(
                        ms.retrieve(query=prompt, top_k=5), timeout=10.0
                    )
                    lines = []
                    for item in items or []:
                        text = str(getattr(item, "content", item) or "").strip()
                        if text:
                            lines.append(f"- {text[:300]}")
                    if lines:
                        memory_block = (
                            "=== Relevant memory ===\n" + "\n".join(lines)
                        )
            except Exception:
                pass  # memory (including its timeout) must never break the query path

        system_block = "\n\n".join(
            b for b in (skill_block, memory_block, context_block) if b
        )

        # Conversation history (fail-open): prepend prior turns of this
        # session so direct chat is multi-turn (cfg/history_on resolved
        # at the top of the function).
        prior_turns: list[dict] = []
        if history_on:
            try:
                prior_turns = get_session_store().get_turns(session_id)
            except Exception:
                pass  # history must never break the query path

        # Build the messages array when history is active: system block
        # (SkillDAG + memory) first, then prior turns. With images the
        # adapter appends the current prompt as an image-parts user
        # message itself; otherwise the current prompt goes in here.
        messages = None
        if history_on:
            messages = []
            if system_block:
                messages.append(
                    {"role": "system", "content": system_block}
                )
            messages.extend(prior_turns)
            if not images:
                messages.append({"role": "user", "content": prompt})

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
                if messages is not None:
                    extra = {"messages": messages}
                elif system_block:
                    extra = {"system_prompt": system_block}
                else:
                    extra = {}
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

        # Persist the completed exchange into the session history
        # (fail-open). Only reached on success — stream errors return
        # early above, so failed prompts don't pollute the session.
        if history_on:
            try:
                get_session_store().append_turns(
                    session_id,
                    prompt,
                    "".join(collected),
                    max_turns=getattr(
                        cfg, "direct_chat_history_max_turns", 20
                    ),
                )
            except Exception:
                pass  # history must never break the query path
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

    # Guest accounting: charge the run against the guest's token budget.
    if has_request_context() and getattr(g, "user_role", None) == "guest" and getattr(g, "guest_record", None):
        guests.record_tokens(g.guest_record["token"], total_tokens)
    # Hosted trial accounting: charge the run against the trial budget.
    if has_request_context() and getattr(g, "trial_user_id", None):
        clients_store.record_trial_tokens(g.trial_user_id, total_tokens)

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
        "workspace": _history_workspace(),
        "prompt": prompt,
        "response": "".join(collected),
        "elapsed": round(elapsed, 3),
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
        },
    })

    # Per-workspace stats (fail-open): persist token/cost usage so the
    # Workspaces panel can aggregate per-workspace totals.
    stats_provider, stats_temp = _stats_model_settings(
        harness, model_used, temperature, thinking
    )
    record_workspace_stats({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "model": model_used,
        "mode": "direct",
        "provider": stats_provider,
        "temperature": stats_temp,
        "thinking": thinking,
        "reasoning_effort": reasoning_effort,
        "prompt": (prompt or "")[:1000],
        "response": "".join(collected)[:2000],
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
            "cached": cached_tokens,
        },
        "cost_usd": cost,
        "elapsed_s": round(elapsed, 3),
        # SkillDAG read-path observability: 0 when nothing was injected.
        "skilldag_chars": len(skill_block or ""),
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
    max_time_sec=0.0,
    mode=AgentMode.WRITE_TEST, auto_confirm=False,
    images=None, reasoning_effort=None, thinking=None,
    context_block="", session_id=None,
    prior_messages: list[dict] | None = None,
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
    # Context files: the agent constructors have no append-to-system-prompt
    # hook (a system_prompt override would REPLACE the agent's default
    # prompt), so the block is prepended to the user goal instead.
    if context_block:
        prompt = f"{context_block}\n\n{prompt}"
    agent = af.create_agent(
        agent_type=agent_type or getattr(af, "default_agent_type", "reflective"),
        model_id=model_id,
        max_steps=max_steps,
        max_time_sec=max_time_sec,
        mode=mode,
        auto_confirm_tools=auto_confirm,
        images=images,
        reasoning_effort=reasoning_effort,
        thinking=thinking,
    )
    # H8 wiring (2026-08-15): identified callers get their preference
    # context injected by the user-profile prompt section. Fail-open —
    # anonymous / API_TOKEN runs simply skip the section.
    if has_request_context():
        agent.user_id = getattr(g, "clerk_user_id", "") or ""

    # Register the live agent keyed by session so the auto-approve
    # route can flip auto_confirm_tools mid-run (the agent reads it at
    # every tool call); removed in the finally at the end of this
    # generator.
    if session_id:
        live_agent_runs.register(session_id, agent)

    try:
        # Merged stream queue: ("step", AgentStep) from the agent loop,
        # ("sse", str) from the permission/question handlers, ("error", exc)
        # and ("done", None) as terminal markers.
        q: asyncio.Queue = asyncio.Queue()

        # Installed unconditionally (not only when auto_confirm is off):
        # the auto-approve toggle can be switched OFF mid-run, and gated
        # tools then need this handler to ask the user.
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

        # Install the question handler in ALL modes (not just PLAN) so
        # agents can ask clarifying questions during write runs too.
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
                run_kwargs = {}
                if prior_messages:
                    run_kwargs["prior_messages"] = prior_messages
                async for step in af.run_agent_streaming(agent, prompt, **run_kwargs):
                    q.put_nowait(("step", step))
            except Exception as exc:
                q.put_nowait(("error", exc))
            finally:
                q.put_nowait(("done", None))

        pump_task = asyncio.ensure_future(_pump())

        final_output_parts: list[str] = []
        last_step: Any = None
        # Per-run token usage accumulated from the steps' token_usage dicts
        # (keyed by step_number — the react agent re-yields the same step on
        # the ACTING -> OBSERVING transition, so last write wins). Using the
        # run's own steps avoids agent.state.total_tokens, which is a LIFETIME
        # cumulative counter for reused agent instances.
        step_tokens: dict = {}

        try:
            # Track which step+action we've already emitted a tool_call for. The
            # react agent yields the SAME step object twice (ACTING, then
            # OBSERVING) — without dedup we'd emit duplicate tool_call events.
            emitted_tool_calls: set[tuple] = set()
            # Dedupe bookkeeping for the step/thought feed (see below).
            emitted_step_status: dict = {}
            emitted_thoughts: dict = {}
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
                tu = getattr(step, "token_usage", None)
                if tu:
                    step_tokens[getattr(step, "step_number", id(step))] = tu
                status = getattr(step, "status", None)
                status_val = status.value if hasattr(status, "value") else str(status)
                step_n = getattr(step, "step_number", None)
                # AgentStep → events. Emit a thought/observation/step feed.
                # Steps are yielded several times (ACTING, then OBSERVING
                # with the result); emitting the full payload each time
                # duplicated every thought/reflection block in the trace.
                # So: 'step' events only on status transitions, and
                # 'thought' events only for content not emitted before
                # (a grown thought — e.g. an appended reflection — emits
                # just its new suffix).
                sd = step.to_dict() if hasattr(step, "to_dict") else None
                if sd and emitted_step_status.get(step_n) != status_val:
                    emitted_step_status[step_n] = status_val
                    yield sse_event("step", sd)
                thought_text = getattr(step, "thought", None)
                if thought_text and emitted_thoughts.get(step_n) != thought_text:
                    prev_thought = emitted_thoughts.get(step_n)
                    if prev_thought and thought_text.startswith(prev_thought):
                        delta = thought_text[len(prev_thought):].strip()
                        if delta:
                            yield sse_event("thought", delta)
                    else:
                        yield sse_event("thought", thought_text)
                    emitted_thoughts[step_n] = thought_text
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
                # Drain any cap warnings the loop queued (time/step/token
                # thresholds crossed) → cap_warning SSE events so the UI
                # can beep + speak + toast before a hard cap lands.
                while getattr(agent, "_pending_cap_warnings", None):
                    warn = agent._pending_cap_warnings.pop(0)
                    pct = warn.get("pct")
                    yield sse_event("cap_warning", {
                        "kind": warn.get("kind", "max_time"),
                        "pct": int(pct * 100) if pct is not None else None,
                        "elapsed": warn.get("elapsed"),
                        "budget": warn.get("budget"),
                        "message": (
                            f"{int(pct * 100)}% of the time budget used "
                            f"({warn.get('elapsed', 0)}s of "
                            f"{warn.get('budget', 0):.0f}s)."
                            if pct is not None else "Time budget warning."
                        ),
                    })
        finally:
            if not pump_task.done():
                pump_task.cancel()

        # Build the aggregate result for stats (cost/tokens/model).
        elapsed = time.time() - started
        # Per-run token usage summed from this run's steps (NOT
        # agent.state.total_tokens — that is a lifetime cumulative counter for
        # reused agents and poisons per-query records).
        run_prompt_tokens = sum(
            int(t.get("prompt_tokens", 0) or 0) for t in step_tokens.values()
        )
        run_completion_tokens = sum(
            int(t.get("completion_tokens", 0) or 0) for t in step_tokens.values()
        )
        total_tokens = sum(
            int(t.get("total_tokens", 0) or 0) for t in step_tokens.values()
        )
        if not total_tokens:
            total_tokens = run_prompt_tokens + run_completion_tokens
        # Context size for the footer stat: the LAST step's prompt tokens.
        # The summed figure above is billing (each step re-sends the whole
        # conversation, so the sum counts the context N times); the last
        # step's prompt is the actual context the model saw — and it drops
        # when the agent compacts its context mid-run.
        last_tu = getattr(last_step, "token_usage", None) if last_step else None
        context_prompt = int(last_tu.get("prompt_tokens", 0) or 0) if last_tu else 0
        if not context_prompt and step_tokens:
            context_prompt = int(
                list(step_tokens.values())[-1].get("prompt_tokens", 0) or 0)
        # Guest accounting: charge the agent run against the guest's budget.
        if has_request_context() and getattr(g, "user_role", None) == "guest" and getattr(g, "guest_record", None):
            guests.record_tokens(g.guest_record["token"], total_tokens)
        # Hosted trial accounting: charge the run against the trial budget.
        if has_request_context() and getattr(g, "trial_user_id", None):
            clients_store.record_trial_tokens(g.trial_user_id, total_tokens)
        model_used = model_id or getattr(agent, "model_id", "")
        # Cost is estimated from the registry per-1K rates — agent steps bypass
        # the mesh cost tracker.
        cost = 0.0
        cfg_cost = harness.registry.get(model_used) if harness else None
        if cfg_cost and total_tokens:
            cost = (
                run_prompt_tokens / 1000 * cfg_cost.cost_per_1k_input
                + run_completion_tokens / 1000 * cfg_cost.cost_per_1k_output
            )

        # SkillDAG mining (optional sidecar, fail-open, fire-and-forget):
        # mine reusable skills from the finished agent run.
        try:
            schedule_mining(prompt, "".join(final_output_parts))
        except Exception:
            pass

        # Independent post-run review pass (Argus §3.2): checks a
        # self-claimed completion against the artifact/trace evidence.
        # Must run BEFORE _record_trace so the verdict lands in the trace
        # via state.context. Observational only — never resumes the run.
        review_info = await _maybe_run_review(harness, agent)

        # Query history (fail-open): record the finished run.
        _record_history({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "mode": "agent",
            "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
            "model": model_used,
            "workspace": _history_workspace(),
            "prompt": prompt,
            "response": "".join(final_output_parts),
            "elapsed": round(elapsed, 3),
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens},
        })

        # Agent trace (fail-open): full step-by-step record of the run.
        try:
            trace_entry = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
                "model": model_used,
                "goal": prompt,
                "response": "".join(final_output_parts),
                "elapsed": round(elapsed, 3),
                "tokens": {"prompt": run_prompt_tokens,
                           "completion": run_completion_tokens,
                           "total": total_tokens},
                "state": agent.state.to_dict() if hasattr(agent, "state") else None,
                # Why the run ended + the time budget, so the Trace panel
                # and Usage aggregation can show how often each cap is hit.
                "stop_reason": (
                    getattr(agent.state, "stop_reason", None)
                    if hasattr(agent, "state") else None
                ),
                "max_time_sec": getattr(agent, "max_time_sec", 0.0),
            }
            _record_trace(trace_entry)
        except Exception:
            pass

        # Per-workspace stats (fail-open): same persistent JSONL store as
        # direct mode, aggregated by the /api/workspaces/stats endpoint.
        stats_provider, stats_temp = _stats_model_settings(
            harness, model_used, None, thinking
        )
        record_workspace_stats({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "model": model_used,
            "mode": "agent",
            "provider": stats_provider,
            "temperature": stats_temp,
            "thinking": thinking,
            "reasoning_effort": reasoning_effort,
            "prompt": (prompt or "")[:1000],
            "response": "".join(final_output_parts)[:2000],
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens,
                       "cached": 0},
            "cost_usd": cost,
            "elapsed_s": round(elapsed, 3),
            # Why the run ended + the time budget, so the Usage tab can
            # aggregate cap-hit frequency for tuning decisions.
            "stop_reason": (
                getattr(agent.state, "stop_reason", None)
                if hasattr(agent, "state") else None
            ),
            "max_time_sec": getattr(agent, "max_time_sec", 0.0),
            # Review pass outcome (Argus §3.2): verdict when the
            # independent reviewer ran, plus whose completion claim the
            # run carries ("independent" / "self").
            "review_verdict": (review_info or {}).get("verdict"),
            "review_source": (
                getattr(agent.state, "context", {}).get("review_source")
                if hasattr(agent, "state") and agent.state is not None
                else None
            ),
        })

        # Plan mode: persist the plan as Plan-N.md in the workspace root
        # (N = highest existing plan number + 1, starting at Plan-0.md).
        # Only on a successfully completed run with non-empty output.
        plan_file = None
        final_text = "".join(final_output_parts).strip()
        last_status = getattr(last_step, "status", None)
        last_status_val = (
            last_status.value if hasattr(last_status, "value") else str(last_status)
        )
        if mode == AgentMode.PLAN and last_status_val == "completed" and final_text:
            plan_file = _write_plan_file(final_text)

        # Derive the structured stop reason + resumability for the UI. A
        # cap-hit (step/token/time) leaves the run resumable so the
        # Continue button can pick up from the persisted message history.
        stop_reason = None
        resumable = False
        if hasattr(agent, "state") and agent.state is not None:
            stop_reason = getattr(agent.state, "stop_reason", None)
        if last_status_val != "completed" and session_id:
            resumable = stop_reason in ("max_steps", "max_tokens", "max_time")

        # Persist the agent's message history so a resumable stop can be
        # continued (the Continue button re-creates an agent seeded with
        # this list). Fail-open: persistence must never break the stream.
        if session_id and resumable:
            try:
                prior = list(getattr(agent, "_messages", []) or [])
                if prior:
                    get_agent_message_store().save(session_id, prior)
            except Exception:
                logger.debug("agent message persist failed", exc_info=True)

        # Surface the review verdict before the terminal done event so
        # the UI can badge a self-claimed success the reviewer disputed.
        if review_info:
            yield sse_event("review", {
                "verdict": review_info.get("verdict"),
                "issues": len(review_info.get("issues") or []),
                "issue_list": review_info.get("issues") or [],
                "next_action": review_info.get("next_action", ""),
                "review_model": review_info.get("review_model"),
                "review_error": bool(review_info.get("review_error")),
            })

        yield sse_event("done", {
            "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
            "model_used": model_used,
            "cost_usd": cost,
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens,
                       "context_prompt": context_prompt},
            "elapsed": round(elapsed, 3),
            "estimated": True,
            "plan_file": plan_file,
            "stop_reason": stop_reason,
            "resumable": resumable,
            "max_time_sec": getattr(agent, "max_time_sec", 0.0),
        })
    finally:
        if session_id:
            live_agent_runs.unregister(session_id)





@bp.route("/api/prompt/tighten", methods=["POST"])
def tighten_prompt():
    """Rewrite a draft prompt tighter via the mesh (one non-streaming call).

    The companion to the "Tighten" button: deterministic, user-triggered
    prompt improvement (with up to 3 clarifying questions when the model
    finds a genuine forking ambiguity), instead of relying on the agent
    deciding to ask mid-run.
    """
    from model_harness.web.runtime import run as harness_run
    import json as _json

    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify(ok=False, error="No prompt text provided."), 400
    if len(text) > 12000:
        return jsonify(
            ok=False, error="Prompt too long to tighten (max 12000 chars)."
        ), 400

    harness = get_harness()
    mesh = getattr(harness, "provider_mesh", None)
    if mesh is None:
        return jsonify(ok=False, error="No provider mesh available."), 503

    meta = (
        "You rewrite prompts for an AI coding/agent console. Tighten the "
        "user's prompt: make it unambiguous and actionable, with concrete "
        "deliverables, paths, and acceptance criteria where inferable - "
        "WITHOUT changing its intent or language, and WITHOUT answering "
        "the prompt itself. If it contains a material ambiguity you cannot "
        "infer (a forking choice, an irreversible action, a missing "
        "target), include up to 3 short clarifying questions.\n"
        "Respond with ONLY a JSON object: {\"prompt\": \"<tightened "
        "prompt>\", \"questions\": [\"<optional question>\", ...]}\n\n"
        "Prompt to tighten:\n" + text
    )
    try:
        resp = harness_run(mesh.query_complete(meta), timeout=90)
    except Exception as exc:
        return jsonify(ok=False, error="Tighten call failed: %s" % exc), 502

    raw = (getattr(resp.message, "content", "") or "").strip()
    # Lenient JSON parse: tolerate code fences or surrounding prose.
    candidate = raw
    fence = re.search(r"```(?:json)?\s*(.*?)```", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1).strip()
    start, end = candidate.find("{"), candidate.rfind("}")
    data = {}
    if start != -1 and end > start:
        try:
            data = _json.loads(candidate[start:end + 1])
        except ValueError:
            data = {}
    tightened = str(data.get("prompt") or "").strip()
    questions = [
        str(q).strip() for q in (data.get("questions") or [])
        if str(q).strip()
    ][:3]
    if not tightened:
        # Model ignored the JSON contract: fall back to its raw reply.
        tightened = raw
        questions = []
    return jsonify(
        ok=True,
        prompt=tightened,
        questions=questions,
        model_used=getattr(resp, "model_used", ""),
        cost_usd=getattr(resp, "cost_usd", 0.0),
    )


__all__ = [
    "bp",
    "MAX_QUERY_IMAGES",
    "MAX_QUERY_IMAGE_BYTES",
    "MAX_CONTEXT_FILES",
    "MAX_CONTEXT_TOTAL_BYTES",
    "MAX_CONTEXT_FILE_CHARS",
]
