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

from model_harness.agents.modes import parse_mode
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
    self_workspace_denied,
)
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

logger = logging.getLogger(__name__)

# S4.3 split: the heavy machinery lives in sibling modules (moved
# verbatim); this facade keeps the blueprint + route functions and
# re-imports the pieces they compose with.
from model_harness.web.query_gates import (  # noqa: E402
    MAX_CONTEXT_FILE_CHARS,
    MAX_CONTEXT_FILES,
    MAX_CONTEXT_TOTAL_BYTES,
    MAX_QUERY_IMAGE_BYTES,
    MAX_QUERY_IMAGES,
    TRIAL_MODELS,
    _build_context_block,
    _history_workspace,
    _stats_model_settings,
    _trial_user_id,
    _validate_context_files,
    _validate_query_inputs,
    subscriber_gate_error,
)
from model_harness.web.query_stream import _query_stream  # noqa: E402
from model_harness.web.direct_chat import _direct_stream_async  # noqa: E402
from model_harness.web.agent_runs import (  # noqa: E402
    _agent_run_async,
    _maybe_run_review,
    _write_plan_file,
)

bp = Blueprint("query", __name__)


#: Max seconds the preflight classifier may spend in the cheap-model call.
PREFLIGHT_MODEL_TIMEOUT = 5.0


def _preflight_model_id() -> str | None:
    """The model id the preflight fallback may call (cheap + configured)."""
    from os import environ

    override = environ.get("PREFLIGHT_CLASSIFIER_MODEL")
    if override:
        return override.strip() or None
    harness = get_harness()
    if harness is None:
        return None
    # Prefer the explicit cheap default when the registry knows it,
    # otherwise the harness default, otherwise the first registered model.
    registry = getattr(harness, "registry", None) or {}
    for candidate in ("deepseek-v4-flash", "glm-5.2"):
        if candidate in registry:
            return candidate
    if getattr(harness, "config", None) is not None:
        default = getattr(harness.config, "default_model", None)
        if default and default in registry:
            return default
    return next(iter(registry), None)


@bp.route("/api/query/preflight", methods=["POST"])
def api_query_preflight():
    """Suggest mode/model corrections before a run spends tokens.

    Body: ``{"prompt": str, "model": str|null}`` — the text to classify and
    the currently selected model (used to suppress "switch to the model you
    already have" suggestions). Returns:

        {"ok": true,
         "suggest": {
            "use_agent": bool|null, "mode": str|null,
            "model_id": str|null, "confidence": float,
            "reason_use_agent": str|null, "reason_mode": str|null,
            "reason_model": str|null},
         "classifier": "heuristic"|"model"|"heuristic+model"}

    Never blocks: on any internal failure returns ``ok`` with all-None
    suggestions (the caller simply shows nothing).
    """
    from model_harness.web import query_intent
    from model_harness.core import profiles

    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    current_model = body.get("model")
    if not prompt:
        return jsonify({"ok": True, "suggest": {}, "classifier": "heuristic"})
    heuristic = query_intent.heuristic_suggest(prompt)
    used_model = False

    async def _classify_with_model() -> dict:
        """Fallback: one cheap completion. Fails open to the heuristic."""
        model_id = _preflight_model_id()
        if model_id is None:
            return heuristic
        harness = get_harness()
        if harness is None:
            return heuristic
        try:
            resp = await harness.query(
                query_intent.classify_prompt(prompt),
                model_id=model_id,
                max_tokens=120,
            )
            parsed = query_intent.parse_model_suggestion(resp.message.content)
        except Exception:
            return heuristic
        merged = dict(heuristic)
        if parsed.get("use_agent") is not None and merged.get("use_agent") is None:
            merged["use_agent"] = parsed["use_agent"]
        if parsed.get("mode") and merged.get("mode") is None:
            merged["mode"] = parsed["mode"]
        if parsed.get("model_id") and merged.get("model_id") is None:
            merged["model_id"] = parsed["model_id"]
        conf = parsed.get("confidence")
        if isinstance(conf, float):
            merged["confidence"] = max(merged.get("confidence") or 0.0,
                                       min(conf, 0.95))
        return merged

    result = heuristic
    if heuristic["confidence"] < query_intent.SUGGEST_THRESHOLD:
        try:
            import asyncio

            result = asyncio.run(
                asyncio.wait_for(_classify_with_model(),
                                 timeout=PREFLIGHT_MODEL_TIMEOUT)
            )
            used_model = True
        except Exception:
            result = heuristic

    # Suggest only above the threshold.
    if (result.get("confidence") or 0.0) < query_intent.SUGGEST_THRESHOLD:
        return jsonify({"ok": True, "suggest": {},
                        "classifier": "heuristic" + ("+model" if used_model else "")})

    suggest = {
        "use_agent": result.get("use_agent"),
        "mode": result.get("mode"),
        "model_id": result.get("model_id"),
        "confidence": result.get("confidence"),
        "reason_use_agent": None,
        "reason_mode": None,
        "reason_model": None,
    }

    # Model tier → registry via per-model profile task_affinity (plan §1:
    # suggestions respect profile data). When the heuristic detected a task
    # tier but no explicit model was suggested, prefer the first registered
    # model whose profile declares affinity for that tier.
    if not suggest["model_id"] and result.get("model_tier"):
        harness = get_harness()
        registry = getattr(harness, "registry", None) or {}
        tier = result["model_tier"]
        candidates = [
            mid for mid in registry
            if tier in profiles.get_task_affinity(mid)
        ]
        if candidates:
            suggest["model_id"] = candidates[0]

    # Reasons for the UI banner. Suppress model suggestions for the model
    # that is already selected.
    if suggest["use_agent"] is not None:
        suggest["reason_use_agent"] = (
            "This prompt looks like a multi-step agent task."
            if suggest["use_agent"]
            else "This prompt looks like a single direct question."
        )
    if suggest["mode"]:
        labels = {"explore": "Explore", "plan": "Plan",
                  "write_test": "Write & Test", "write_no_test": "Write (no test)"}
        suggest["reason_mode"] = "Suggested agent mode: %s." % labels.get(
            suggest["mode"], suggest["mode"])
    if suggest["model_id"] and suggest["model_id"] != current_model:
        harness = get_harness()
        registry = getattr(harness, "registry", None) or {}
        if suggest["model_id"] in registry:
            suggest["reason_model"] = (
                "A profile suggests %s for this kind of task."
                % suggest["model_id"])
        else:
            suggest["model_id"] = None
            suggest["reason_model"] = None
    elif suggest["model_id"]:
        suggest["model_id"] = None

    # Record the suggestion for outcome tuning (see plan: outcome logging).
    _record_preflight(prompt, current_model, result, used_model)

    return jsonify({"ok": True, "suggest": suggest,
                    "classifier": "heuristic" + ("+model" if used_model else "")})


def _record_preflight(prompt: str, current_model, result: dict, used_model: bool) -> None:
    """Append one JSONL line to <DATA_DIR>/preflight_log.jsonl (tuning data).

    Fail-open: logging problems never affect the response. Cap file growth
    by rotating at ~10k lines (oldest dropped, best-effort).
    """
    import json as _json
    import os as _os
    from pathlib import Path as _Path

    try:
        data_dir = _os.environ.get("DATA_DIR") or _os.environ.get("HARNESS_DATA_DIR")
        if not data_dir:
            return
        path = _Path(data_dir) / "preflight_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = _json.dumps({
            "ts": datetime.utcnow().isoformat() + "Z",
            "prompt": prompt[:500],
            "current_model": current_model,
            "suggested": {
                "use_agent": result.get("use_agent"),
                "mode": result.get("mode"),
                "model_id": result.get("model_id"),
                "confidence": result.get("confidence"),
            },
            "classifier": "heuristic" + ("+model" if used_model else ""),
        }, ensure_ascii=False)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(entry + "\n")
        # Rotate at 10k lines (keep the newest 9k, best-effort).
        if path.stat().st_size > 4_000_000:
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) > 10_000:
                path.write_text("\n".join(lines[-9_000:]) + "\n",
                                encoding="utf-8")
    except OSError:
        return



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
    # Self-workspace moat (role-gated, 2026-09-03): the operator may work on
    # the app's own source in any mode (self-maintenance); everyone else is
    # denied entirely — no run that could read or modify the app tree.
    if self_workspace_denied():
        return Response(
            json_dumps({"event": "error", "data":
                "This workspace is the application's own source code, which is "
                "read-protected. Ask the operator, or work in your own workspace."}),
            status=403, mimetype="application/json",
        )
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

    # Paid subscriber shared-model gate: tier's shared models within the
    # tier's dollar budget; anything else needs the user's own key.
    subscriber_error = subscriber_gate_error(model_id)
    if subscriber_error:
        return Response(
            json_dumps({"event": "error", "data": subscriber_error}),
            status=402, mimetype="application/json",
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
    if self_workspace_denied():
        return _error_response(
            RuntimeError("This workspace is the application's own source code, "
                         "which is read-protected."), status=403)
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
    if self_workspace_denied():
        return Response(
            json_dumps({"event": "error", "data":
                "This workspace is the application's own source code, which is "
                "read-protected. Ask the operator, or work in your own workspace."}),
            status=403, mimetype="application/json",
        )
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
