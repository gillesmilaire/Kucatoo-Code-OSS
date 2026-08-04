"""
Trace analysis routes — list, analyze, and ask questions about agent traces.

Endpoints:
  GET  /api/traces            — list available trace files
  POST /api/trace/analyze     — summarize + analyze a trace with a configurable LLM
  POST /api/trace/ask         — follow-up Q&A on a trace (multi-turn)
  POST /api/trace/save        — save the current query's trace text (floppy icon)
  GET  /api/trace/state       — per-session analysis state (trace, model, messages)
  GET  /api/trace/settings    — read trace-analysis LLM preference
  POST /api/trace/settings    — write trace-analysis LLM preference

The analysis conversation is fully independent of the live query stream.
When the client passes its ``session_id``, conversation state is managed
server-side (TraceAnalysisStore): reloads resume the discussion, and a
session with no state yet defaults to DEFAULT_ANALYSIS_MODEL.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, request

from model_harness.web.routes_common import (
    _safe_filename,
    get_harness,
)
from model_harness.web.runtime import run
from model_harness.web.sessions import (
    DEFAULT_ANALYSIS_MODEL,
    get_trace_analysis_store,
)
from model_harness.web.streaming import json_dumps

logger = logging.getLogger(__name__)

bp = Blueprint("trace", __name__)

# ── Trace storage ────────────────────────────────────────────────────
# Set once per app via set_trace_dirs() from register_routes().

_TRACES_DIR: Path | None = None
_RESPONSES_DIR: Path | None = None
_SETTINGS_PATH: Path | None = None

#: Max chars of summarized trace sent to the analysis LLM.
_MAX_SUMMARY_CHARS = 12_000

_REFLECTION_BLOCK_RE = re.compile(
    r"\[Reflection:\s*\w+\]\s*\[Reasoning:[^\]]*\]", re.DOTALL
)


def set_trace_dirs(
    traces_dir: Path | None,
    responses_dir: Path | None,
    data_dir: Path | None,
) -> None:
    """Point the trace routes at the storage dirs (called once per app)."""
    global _TRACES_DIR, _RESPONSES_DIR, _SETTINGS_PATH
    _TRACES_DIR = traces_dir
    _RESPONSES_DIR = responses_dir
    if data_dir:
        _SETTINGS_PATH = data_dir / "trace_analysis_settings.json"


# ── Trace summarizer ─────────────────────────────────────────────────


def _dedup_lines(text: str, max_repeats: int = 2) -> str:
    lines = text.split("\n")
    out: list[str] = []
    prev = None
    count = 0
    for line in lines:
        if line == prev:
            count += 1
            if count > max_repeats:
                continue
        else:
            prev = line
            count = 1
        out.append(line)
    return "\n".join(out)


def summarize_trace(raw: str) -> str:
    """Reduce a raw trace to a compact skeleton for LLM analysis.

    Strips model-echoed reflection blocks, collapses duplicate lines,
    and keeps only the structurally important lines ([thought], [tool],
    [reflecting], [obs], [Retry], [Change of plan], [BUDGET]).
    """
    text = _REFLECTION_BLOCK_RE.sub("", raw)
    text = _dedup_lines(text, max_repeats=1)

    keep_prefixes = (
        "[thought]", "[tool]", "[reflecting]", "[obs]", "[observing]",
        "[Retry", "[Change of plan", "[BUDGET]", "[thinking]",
    )
    lines: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(keep_prefixes):
            lines.append(stripped)
        elif stripped.startswith("Goal:") or stripped.startswith("Starting"):
            lines.append(stripped)

    summary = "\n".join(lines)
    if len(summary) > _MAX_SUMMARY_CHARS:
        summary = summary[:_MAX_SUMMARY_CHARS] + "\n... [truncated]"
    return summary


def _load_trace(path_str: str) -> str | None:
    """Read a trace file, searching both trace dirs."""
    p = Path(path_str)
    if p.is_file():
        return p.read_text(encoding="utf-8", errors="replace")
    for d in (_TRACES_DIR, _RESPONSES_DIR):
        if d:
            candidate = d / p.name
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace")
    return None


# ── LLM helper ───────────────────────────────────────────────────────

_ANALYSIS_SYSTEM_PROMPT = """\
You are a trace analyst for an AI agent system. You receive a summarized \
agent execution trace and help the user understand what happened, diagnose \
failures, and suggest concrete fixes.

Focus on:
- Step budget allocation (too much recon? too little implementation?)
- Reflection quality (are assessments accurate? is the agent self-correcting?)
- Tool usage patterns (wrong tool? repeated calls? missing ask_user?)
- Where the agent got stuck and why
- Concrete, actionable recommendations

Be specific. Reference step numbers. Don't repeat the trace back — analyze it.
"""


def _get_analysis_model(session_id: str | None = None) -> str:
    """Resolve the analysis model.

    Order: per-session state → saved settings preference →
    DEFAULT_ANALYSIS_MODEL (DeepSeek V4 Flash when no state exists).
    """
    if session_id:
        model = get_trace_analysis_store().get_model(session_id)
        if model:
            return model
    if _SETTINGS_PATH and _SETTINGS_PATH.is_file():
        try:
            data = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
            model = data.get("analysis_model", "")
            if model:
                return model
        except Exception:
            pass
    return DEFAULT_ANALYSIS_MODEL


async def _llm_query(
    messages: list[dict],
    model_id: str | None = None,
) -> str:
    """One-shot LLM call via the provider mesh."""
    harness = get_harness()
    if harness is None or harness.provider_mesh is None:
        return "Error: provider mesh not available."
    model = model_id or _get_analysis_model()
    resp = await harness.provider_mesh.query_complete(
        "",
        model_id=model,
        messages=messages,
    )
    return resp.message.content


# ── Routes ───────────────────────────────────────────────────────────


@bp.route("/api/traces", methods=["GET"])
def list_traces():
    """List available trace files, newest first."""
    entries: list[dict] = []
    for d, kind in ((_TRACES_DIR, "json"), (_RESPONSES_DIR, "text")):
        if not d or not d.is_dir():
            continue
        pattern = "*.json" if kind == "json" else "*.trace.txt"
        for f in sorted(d.glob(pattern), reverse=True):
            try:
                stat = f.stat()
                entries.append({
                    "name": f.name,
                    "path": str(f),
                    "kind": kind,
                    "size": stat.st_size,
                    "modified": datetime.fromtimestamp(
                        stat.st_mtime
                    ).isoformat(),
                })
            except OSError:
                continue
    entries.sort(key=lambda e: e["modified"], reverse=True)
    return Response(
        json_dumps({"ok": True, "traces": entries[:50]}),
        mimetype="application/json",
    )


@bp.route("/api/trace/analyze", methods=["POST"])
def analyze_trace():
    """Summarize and analyze a trace file."""
    body = request.get_json(silent=True) or {}
    trace_path = body.get("trace_path", "")
    question = body.get("question", "")
    model_id = body.get("model_id")
    session_id = body.get("session_id") or None

    raw = _load_trace(trace_path)
    if raw is None:
        return Response(
            json_dumps({"ok": False, "error": f"Trace not found: {trace_path}"}),
            status=404, mimetype="application/json",
        )

    summary = summarize_trace(raw)
    user_content = f"## Agent Trace Summary\n\n```\n{summary}\n```"
    if question:
        user_content += f"\n\n## Question\n\n{question}"
    else:
        user_content += (
            "\n\nAnalyze this trace. Identify the key problems, "
            "where the agent went wrong, and what concrete changes "
            "to the harness or prompts would prevent the failure."
        )

    messages = [
        {"role": "system", "content": _ANALYSIS_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]

    model = model_id or _get_analysis_model(session_id)
    try:
        analysis = run(_llm_query(messages, model))
    except Exception as e:
        logger.warning("Trace analysis failed", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    if session_id:
        # Managed session state: this analysis becomes the conversation
        # baseline for follow-ups and reloads.
        get_trace_analysis_store().set_state(
            session_id,
            trace_path=trace_path,
            model_id=model,
            messages=[
                {"role": "user", "content": "(initial analysis request)"},
                {"role": "assistant", "content": analysis},
            ],
        )

    return Response(
        json_dumps({
            "ok": True,
            "analysis": analysis,
            "summary_chars": len(summary),
            "raw_chars": len(raw),
            "model": model,
        }),
        mimetype="application/json",
    )


@bp.route("/api/trace/ask", methods=["POST"])
def ask_trace():
    """Follow-up Q&A on a trace (multi-turn conversation).

    With ``session_id`` the conversation is managed server-side: the
    client sends only the new ``question`` and the store holds the
    history. Without it the legacy client-supplied ``messages`` array
    is used (backwards compatible).
    """
    body = request.get_json(silent=True) or {}
    trace_path = body.get("trace_path", "")
    model_id = body.get("model_id")
    session_id = body.get("session_id") or None
    store = get_trace_analysis_store()

    if session_id:
        question = (body.get("question") or "").strip()
        if not question:
            return Response(
                json_dumps({"ok": False, "error": "No question provided."}),
                status=400, mimetype="application/json",
            )
        state = store.get_state(session_id)
        if state is not None:
            trace_path = trace_path or state["trace_path"]
            history = state["messages"]
        else:
            # No state yet (e.g. store evicted): start a fresh history.
            history = []
        raw = _load_trace(trace_path)
        summary = summarize_trace(raw) if raw else "(trace not found)"
        model = model_id or (state["model_id"] if state else None) \
            or _get_analysis_model(session_id)
        if model_id and state is not None and model_id != state["model_id"]:
            # User switched the panel select mid-session — persist it so
            # a reload restores the model they actually chose.
            store.set_model(session_id, model_id)
        full_messages = [
            {"role": "system", "content": (
                _ANALYSIS_SYSTEM_PROMPT
                + f"\n\n## Trace under discussion\n\n```\n{summary}\n```"
            )},
        ] + history + [{"role": "user", "content": question}]
        try:
            answer = run(_llm_query(full_messages, model))
        except Exception as e:
            logger.warning("Trace Q&A failed", exc_info=True)
            return Response(
                json_dumps({"ok": False, "error": str(e)}),
                status=500, mimetype="application/json",
            )
        if state is not None:
            store.append_exchange(session_id, question, answer)
        else:
            store.set_state(
                session_id,
                trace_path=trace_path,
                model_id=model,
                messages=[
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": answer},
                ],
            )
        return Response(
            json_dumps({"ok": True, "answer": answer, "model": model}),
            mimetype="application/json",
        )

    messages = body.get("messages", [])
    if not messages:
        return Response(
            json_dumps({"ok": False, "error": "No messages provided."}),
            status=400, mimetype="application/json",
        )

    raw = _load_trace(trace_path)
    summary = summarize_trace(raw) if raw else "(trace not found)"

    full_messages = [
        {"role": "system", "content": (
            _ANALYSIS_SYSTEM_PROMPT
            + f"\n\n## Trace under discussion\n\n```\n{summary}\n```"
        )},
    ] + messages

    try:
        answer = run(_llm_query(full_messages, model_id))
    except Exception as e:
        logger.warning("Trace Q&A failed", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    return Response(
        json_dumps({"ok": True, "answer": answer}),
        mimetype="application/json",
    )


@bp.route("/api/trace/state", methods=["GET"])
def get_trace_state():
    """Return the managed trace-analysis state for a session.

    The frontend calls this when opening the analysis panel: existing
    state restores the conversation and model after a reload; ``null``
    means no state yet — the panel should then offer default_model.
    """
    session_id = request.args.get("session_id", "")
    if not session_id:
        return Response(
            json_dumps({"ok": False, "error": "'session_id' is required."}),
            status=400, mimetype="application/json",
        )
    state = get_trace_analysis_store().get_state(session_id)
    return Response(
        json_dumps({
            "ok": True,
            "state": state,
            "default_model": DEFAULT_ANALYSIS_MODEL,
        }),
        mimetype="application/json",
    )


@bp.route("/api/trace/save", methods=["POST"])
def save_trace():
    """Save the current query's trace text (floppy icon button)."""
    body = request.get_json(silent=True) or {}
    trace_text = (body.get("trace_text") or "").strip()
    if not trace_text:
        return Response(
            json_dumps({"ok": False, "error": "Empty trace."}),
            status=400, mimetype="application/json",
        )

    target_dir = _RESPONSES_DIR
    if target_dir is None:
        return Response(
            json_dumps({"ok": False, "error": "No responses dir configured."}),
            status=500, mimetype="application/json",
        )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = body.get("name", "")
        slug = _safe_filename(name[:60]) if name else "trace"
        path = target_dir / f"{stamp}_{slug}.trace.txt"
        path.write_text(trace_text, encoding="utf-8")
    except Exception as e:
        logger.warning("Failed to save trace", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    return Response(
        json_dumps({
            "ok": True,
            "filename": path.name,
            "path": str(path),
        }),
        mimetype="application/json",
    )


@bp.route("/api/trace/settings", methods=["GET"])
def get_trace_settings():
    """Read the trace-analysis LLM preference."""
    data: dict = {}
    if _SETTINGS_PATH and _SETTINGS_PATH.is_file():
        try:
            data = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    data.setdefault("analysis_model", _get_analysis_model())
    return Response(
        json_dumps({"ok": True, "settings": data}),
        mimetype="application/json",
    )


@bp.route("/api/trace/settings", methods=["POST"])
def set_trace_settings():
    """Write the trace-analysis LLM preference."""
    body = request.get_json(silent=True) or {}
    if _SETTINGS_PATH is None:
        return Response(
            json_dumps({"ok": False, "error": "No data dir configured."}),
            status=500, mimetype="application/json",
        )
    try:
        _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing: dict = {}
        if _SETTINGS_PATH.is_file():
            existing = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
        existing.update({
            k: v for k, v in body.items()
            if k in ("analysis_model",)
        })
        _SETTINGS_PATH.write_text(
            json_dumps(existing, indent=2), encoding="utf-8"
        )
    except Exception as e:
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )
    return Response(
        json_dumps({"ok": True, "settings": existing}),
        mimetype="application/json",
    )
