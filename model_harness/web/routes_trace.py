"""
Trace analysis routes — list, analyze, and ask questions about agent traces.

Endpoints:
  GET  /api/traces            — list available trace files
  POST /api/trace/analyze     — summarize + analyze a trace with a configurable LLM
  POST /api/trace/ask         — follow-up Q&A on a trace (multi-turn)
  POST /api/trace/save        — save the current query's trace text (floppy icon)
  POST /api/analysis/save     — save the full analysis result set as companion
                                files (prompt/response/trace/analysis, one
                                shared sortable base name)
  GET  /api/trace/state       — per-session analysis state (trace, model, messages)
  GET  /api/trace/settings    — read trace-analysis LLM preference
  POST /api/trace/settings    — write trace-analysis LLM preference
  POST /api/analysis/response — analyze a prompt/response pair (optionally with
                                its trace — all three together)
  POST /api/analysis/series   — analyze the prompt/response series recorded
                                under the active workspace
  POST /api/analysis/ask      — follow-up Q&A for response/series analyses
  GET  /api/analysis/log      — scored analysis log + aggregates (quantified
                                improvement over time)

The analysis conversation is fully independent of the live query stream.
When the client passes its ``session_id``, conversation state is managed
server-side (TraceAnalysisStore): reloads resume the discussion, and a
session with no state yet defaults to DEFAULT_ANALYSIS_MODEL.

Every initial analysis is appended to ``<data_dir>/analysis_log.jsonl`` with
deterministic subject metrics and a parsed SCORES block (the prompts ask the
LLM for 1-10 ratings), so improvement can be quantified by diffing windows.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, request

from model_harness.web.routes_common import (
    _read_history,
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


def _analysis_save_dir() -> Path | None:
    """Resolve the directory ``/api/analysis/save`` writes companion files to.

    Precedence (all :mod:`pathlib`-based, so cross-platform):

    1. ``ANALYSIS_DIR`` env var — an absolute path, or one relative to the
       active workspace. Lets a deployment relocate analyses away from the
       workspace's ``docs/analysis``.
    2. ``<active workspace>/docs/analysis`` — the default: analyses land in
       the project being worked on. (get_workspace_root() always returns a
       path — the cwd as last resort — so this is the normal path.)
    3. ``_RESPONSES_DIR`` — legacy fallback used only when the workspace
       root cannot be resolved at all (e.g. it raises) and no override is
       set.

    Returns ``None`` only when none of the above can be resolved.
    """
    import os

    from model_harness.tools.ported import common as ported_common

    override = os.environ.get("ANALYSIS_DIR", "").strip()
    try:
        ws = ported_common.get_workspace_root()
    except Exception:
        ws = None

    if override:
        op = Path(override)
        return op if op.is_absolute() else (ws / op if ws else op)
    if ws is not None:
        return ws / "docs" / "analysis"
    return _RESPONSES_DIR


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


# Single trace lines can be huge (one line = a whole tool call, e.g. a
# 20KB write_file payload). Cap each line so no single call crowds out
# the rest of the trace — and say how much was cut, so analyzers can
# still verify sizes (the full content lives in the run record).
_MAX_LINE_CHARS = 2_000


def _clip_line(line: str) -> str:
    if len(line) <= _MAX_LINE_CHARS:
        return line
    return (line[:_MAX_LINE_CHARS]
            + " … [content truncated for display, %d chars total]" % len(line))


def summarize_trace(raw: str) -> str:
    """Reduce a raw trace to a compact skeleton for LLM analysis.

    Strips model-echoed reflection blocks, collapses duplicate lines,
    and keeps only the structurally important lines ([thought], [tool],
    [reflecting], [obs], [Retry], [Change of plan], [BUDGET]). Lines
    longer than _MAX_LINE_CHARS are clipped with an explicit
    "[content truncated for display, N chars total]" marker; the whole
    summary is then capped at _MAX_SUMMARY_CHARS.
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
            lines.append(_clip_line(stripped))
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

Trace display conventions: a line ending in "[content truncated for \
display, N chars total]" means that tool call/result was longer than the \
per-line display cap — the full content exists in the run record, and N \
tells you its total size. Do not report such truncation as data loss; \
only flag it if the missing portion is material to the analysis.
"""

#: Appended to every analysis system prompt: the LLM must finish with a
#: machine-readable scores line so analyses can be compared quantitatively.
_SCORES_INSTRUCTION = (
    "\n\nEnd your answer with a final line exactly of the form:\n"
    'SCORES: {"quality": N, "efficiency": N, "process": N}\n'
    "where each N is an integer 1-10 (10 = best)."
)

_PAIR_ANALYSIS_SYSTEM_PROMPT = """\
You are an analyst for an AI assistant's prompt/response exchanges. You \
receive a user's prompt and the assistant's response (sometimes also the \
agent trace that produced it) and help the user judge and improve quality.

Focus on:
- Does the response actually answer the prompt? (correctness, completeness)
- Clarity and structure of the response
- When a trace is included: how the process shaped the answer (wasted \
steps, wrong turns, good recoveries)
- Concrete, actionable improvements to the prompt, harness, or workflow

Be specific. Don't repeat the exchange back — analyze it.
"""

_SERIES_ANALYSIS_SYSTEM_PROMPT = """\
You are an analyst reviewing a chronological series of prompt/response \
pairs from one workspace of an AI assistant. Identify how the work is \
evolving and where the harness or workflow helps or hinders.

Focus on:
- Recurring themes and repeated failure modes across the runs
- Whether responses are getting better or worse over the series
- Token/time efficiency trends visible in the runs
- Concrete, actionable recommendations

Be specific. Reference run numbers. Don't repeat the series back — analyze it.
"""


# ── Analysis log (quantified improvement over time) ──────────────────
#: Append-only JSONL, one record per initial analysis.
_ANALYSIS_LOG_NAME = "analysis_log.jsonl"

#: Lenient extractor for the trailing SCORES: {...} line.
_SCORES_RE = re.compile(r"SCORES:\s*(\{[^{}]*\})", re.IGNORECASE)


def _analysis_log_path() -> Path | None:
    # _SETTINGS_PATH is <data_dir>/trace_analysis_settings.json.
    return (_SETTINGS_PATH.parent / _ANALYSIS_LOG_NAME) if _SETTINGS_PATH else None


def _active_workspace_rel() -> str:
    """Active workspace relative to the workspaces root ("" when unknown)."""
    try:
        from model_harness.tools.ported import common as ported_common
        from model_harness.web.routes_workspaces import _workspace_rel
        return _workspace_rel(ported_common.get_workspace_root()) or ""
    except Exception:
        return ""


def _log_analysis(record: dict) -> None:
    """Append one analysis record to the JSONL log (fail-open)."""
    path = _analysis_log_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json_dumps(record) + "\n")
    except Exception:
        logger.warning("Failed to log analysis", exc_info=True)


def _read_analysis_log(limit: int = 500) -> list[dict]:
    """Read up to ``limit`` most recent analysis records, newest first."""
    path = _analysis_log_path()
    if path is None or not path.exists():
        return []
    try:
        entries = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
        return entries[-limit:][::-1]
    except Exception:
        logger.warning("Failed to read analysis log", exc_info=True)
        return []


def _parse_scores(answer: str) -> dict:
    """Extract the trailing ``SCORES: {...}`` block (numeric fields only)."""
    matches = _SCORES_RE.findall(answer or "")
    if not matches:
        return {}
    try:
        data = json.loads(matches[-1])
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, (int, float))}


def _trace_metrics(raw: str) -> dict:
    """Deterministic trace stats — no LLM needed to compare runs."""
    lines = [l.strip() for l in raw.splitlines()]
    return {
        "steps": sum(1 for l in lines if l.startswith("[thought]")),
        "tool_calls": sum(1 for l in lines if l.startswith("[tool]")),
        "failures": sum(1 for l in lines if l.lower().startswith("[failed")),
        "retries": sum(1 for l in lines if l.startswith("[Retry")),
        "chars": len(raw),
    }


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
        {"role": "system", "content": _ANALYSIS_SYSTEM_PROMPT + _SCORES_INSTRUCTION},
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

    scores = _parse_scores(analysis)
    _log_analysis({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "kind": "trace",
        "workspace": _active_workspace_rel(),
        "model": model,
        "session_id": session_id or "",
        "subject": {"trace_path": trace_path},
        "metrics": _trace_metrics(raw),
        "scores": scores,
        "analysis_chars": len(analysis),
    })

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
            "scores": scores,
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


@bp.route("/api/analysis/response", methods=["POST"])
def analyze_response():
    """Analyze a prompt/response pair, optionally with its agent trace.

    The pair text comes from the client (the live panels); the trace is
    saved first via /api/trace/save and referenced by path.
    """
    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    response_text = (body.get("response") or "").strip()
    if not prompt or not response_text:
        return Response(
            json_dumps({"ok": False, "error": "'prompt' and 'response' are required."}),
            status=400, mimetype="application/json",
        )
    include_trace = bool(body.get("include_trace"))
    trace_path = body.get("trace_path") or ""
    model_id = body.get("model_id")
    session_id = body.get("session_id") or None

    sections = [f"## Prompt\n\n{prompt}", f"## Response\n\n{response_text}"]
    raw_trace = None
    if include_trace and trace_path:
        raw_trace = _load_trace(trace_path)
        if raw_trace:
            sections.append(
                f"## Agent Trace Summary\n\n```\n{summarize_trace(raw_trace)}\n```"
            )
    instruction = (
        "Analyze this prompt/response exchange. Does the response actually "
        "answer the prompt? Identify correctness, completeness, and clarity "
        "issues, and suggest concrete improvements to the prompt or the "
        "harness."
    )
    if raw_trace:
        instruction += (
            " The trace shows how the answer was produced — use it to "
            "explain how the process shaped the response (wasted steps, "
            "wrong turns, good recoveries)."
        )
    user_content = "\n\n".join(sections) + "\n\n" + instruction

    messages = [
        {"role": "system", "content": _PAIR_ANALYSIS_SYSTEM_PROMPT + _SCORES_INSTRUCTION},
        {"role": "user", "content": user_content},
    ]
    model = model_id or _get_analysis_model(session_id)
    try:
        analysis = run(_llm_query(messages, model))
    except Exception as e:
        logger.warning("Response analysis failed", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    scores = _parse_scores(analysis)
    metrics: dict = {
        "prompt_chars": len(prompt),
        "response_chars": len(response_text),
        "trace_included": bool(raw_trace),
    }
    tokens = body.get("tokens")
    if isinstance(tokens, dict) and isinstance(tokens.get("total"), (int, float)):
        metrics["tokens_total"] = tokens["total"]
    if isinstance(body.get("elapsed"), (int, float)):
        metrics["elapsed"] = body["elapsed"]
    if raw_trace:
        metrics.update(_trace_metrics(raw_trace))

    workspace = _active_workspace_rel()
    _log_analysis({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "kind": "response",
        "workspace": workspace,
        "model": model,
        "session_id": session_id or "",
        "subject": {
            "prompt_sha1": hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12],
            "trace_path": trace_path if raw_trace else "",
        },
        "metrics": metrics,
        "scores": scores,
        "analysis_chars": len(analysis),
    })

    if session_id:
        get_trace_analysis_store().set_state(
            session_id,
            trace_path=trace_path if raw_trace else "",
            model_id=model,
            messages=[
                {"role": "user", "content": "(initial analysis request)"},
                {"role": "assistant", "content": analysis},
            ],
            kind="response",
            context=user_content,
        )

    return Response(
        json_dumps({
            "ok": True,
            "analysis": analysis,
            "model": model,
            "scores": scores,
            "trace_included": bool(raw_trace),
        }),
        mimetype="application/json",
    )


@bp.route("/api/analysis/series", methods=["POST"])
def analyze_series():
    """Analyze the prompt/response series recorded under the active workspace."""
    body = request.get_json(silent=True) or {}
    model_id = body.get("model_id")
    session_id = body.get("session_id") or None

    workspace = _active_workspace_rel()
    entries = [e for e in _read_history(500) if e.get("workspace") == workspace]
    if not entries:
        return Response(
            json_dumps({
                "ok": False,
                "error": "No history recorded for this workspace yet "
                         "(only runs made since workspace tagging was added qualify).",
            }),
            status=404, mimetype="application/json",
        )
    # Newest 15, presented oldest → newest.
    recent = entries[:15][::-1]

    parts = []
    total_tokens = 0
    elapsed_values = []
    model_counts: dict = {}
    for i, e in enumerate(recent, 1):
        prompt = (e.get("prompt") or "")[:800]
        response = (e.get("response") or "")[:1200]
        parts.append(
            f"### Run {i} — {e.get('ts', '?')} ({e.get('mode', '?')}, {e.get('model', '?')})\n"
            f"Prompt: {prompt}\nResponse: {response}"
        )
        tok = (e.get("tokens") or {}).get("total")
        if isinstance(tok, (int, float)):
            total_tokens += tok
        if isinstance(e.get("elapsed"), (int, float)):
            elapsed_values.append(e["elapsed"])
        model_counts[e.get("model", "?")] = model_counts.get(e.get("model", "?"), 0) + 1

    metrics = {
        "run_count": len(recent),
        "total_tokens": total_tokens,
        "mean_elapsed": round(sum(elapsed_values) / len(elapsed_values), 3) if elapsed_values else None,
        "models": model_counts,
    }

    # Prior series record for this workspace → quantify movement.
    prior_section = ""
    prior = next(
        (r for r in _read_analysis_log(200)
         if r.get("kind") == "series" and r.get("workspace") == workspace),
        None,
    )
    if prior:
        prior_section = (
            "\n\n## Previous analysis of this workspace\n\n"
            f"At {prior.get('ts', '?')} the scores were "
            f"{json_dumps(prior.get('scores') or {})} and the metrics were "
            f"{json_dumps(prior.get('metrics') or {})}.\n"
            "State explicitly what improved or regressed since then, with numbers."
        )

    instruction = (
        "Analyze this chronological series of prompt/response pairs from one "
        "workspace. Identify recurring themes, repeated failure modes, and how "
        "the usage is evolving. Suggest concrete workflow or harness "
        "improvements."
    )
    user_content = (
        f"## Run series (workspace: {workspace or 'root'}, {len(recent)} runs)\n\n"
        + "\n\n".join(parts)
        + prior_section
        + "\n\n" + instruction
    )

    messages = [
        {"role": "system", "content": _SERIES_ANALYSIS_SYSTEM_PROMPT + _SCORES_INSTRUCTION},
        {"role": "user", "content": user_content},
    ]
    model = model_id or _get_analysis_model(session_id)
    try:
        analysis = run(_llm_query(messages, model))
    except Exception as e:
        logger.warning("Series analysis failed", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    scores = _parse_scores(analysis)
    _log_analysis({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "kind": "series",
        "workspace": workspace,
        "model": model,
        "session_id": session_id or "",
        "subject": {
            "workspace": workspace,
            "window": [recent[0].get("ts", ""), recent[-1].get("ts", "")],
        },
        "metrics": metrics,
        "scores": scores,
        "analysis_chars": len(analysis),
    })

    if session_id:
        get_trace_analysis_store().set_state(
            session_id,
            trace_path="",
            model_id=model,
            messages=[
                {"role": "user", "content": "(initial series analysis request)"},
                {"role": "assistant", "content": analysis},
            ],
            kind="series",
            context=user_content,
        )

    return Response(
        json_dumps({
            "ok": True,
            "analysis": analysis,
            "model": model,
            "scores": scores,
            "run_count": len(recent),
            "workspace": workspace,
        }),
        mimetype="application/json",
    )


@bp.route("/api/analysis/ask", methods=["POST"])
def analysis_ask():
    """Follow-up Q&A for response/series analyses (managed session state).

    The initial analysis stored its assembled context server-side, so the
    client sends only the new question.
    """
    body = request.get_json(silent=True) or {}
    session_id = body.get("session_id") or None
    question = (body.get("question") or "").strip()
    model_id = body.get("model_id")
    if not session_id or not question:
        return Response(
            json_dumps({"ok": False, "error": "'session_id' and 'question' are required."}),
            status=400, mimetype="application/json",
        )
    store = get_trace_analysis_store()
    state = store.get_state(session_id)
    if state is None or not state.get("context"):
        return Response(
            json_dumps({"ok": False, "error": "No analysis in progress — run one first."}),
            status=400, mimetype="application/json",
        )

    model = model_id or state["model_id"] or _get_analysis_model(session_id)
    if model_id and model_id != state["model_id"]:
        store.set_model(session_id, model_id)
    system = _SERIES_ANALYSIS_SYSTEM_PROMPT if state.get("kind") == "series" \
        else _PAIR_ANALYSIS_SYSTEM_PROMPT
    full_messages = [
        {"role": "system", "content": (
            system + _SCORES_INSTRUCTION
            + f"\n\n## Under discussion\n\n{state['context']}"
        )},
    ] + state["messages"] + [{"role": "user", "content": question}]
    try:
        answer = run(_llm_query(full_messages, model))
    except Exception as e:
        logger.warning("Analysis Q&A failed", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )
    store.append_exchange(session_id, question, answer)
    return Response(
        json_dumps({"ok": True, "answer": answer, "model": model}),
        mimetype="application/json",
    )


@bp.route("/api/analysis/log", methods=["GET"])
def analysis_log_read():
    """Recent analysis records plus aggregates — for quantified improvement.

    Query params: ``workspace`` (rel path; omit for all), ``kind``
    (trace|response|series; omit for all), ``limit`` (default 50).
    Aggregates: record count, mean of each numeric score, and mean trace
    failure rate — diff two windows to measure movement.
    """
    workspace = request.args.get("workspace")
    kind = request.args.get("kind")
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 500))
    except ValueError:
        limit = 50

    records = _read_analysis_log(500)
    if workspace is not None:
        records = [r for r in records if r.get("workspace") == workspace]
    if kind:
        records = [r for r in records if r.get("kind") == kind]
    records = records[:limit]

    score_sums: dict = {}
    score_counts: dict = {}
    failure_rates = []
    for r in records:
        for k, v in (r.get("scores") or {}).items():
            if isinstance(v, (int, float)):
                score_sums[k] = score_sums.get(k, 0) + v
                score_counts[k] = score_counts.get(k, 0) + 1
        m = r.get("metrics") or {}
        if r.get("kind") == "trace" and m.get("steps"):
            failure_rates.append(m.get("failures", 0) / m["steps"])

    aggregates = {
        "count": len(records),
        "mean_scores": {
            k: round(score_sums[k] / score_counts[k], 2) for k in score_sums
        },
        "mean_trace_failure_rate": (
            round(sum(failure_rates) / len(failure_rates), 3) if failure_rates else None
        ),
    }
    return Response(
        json_dumps({"ok": True, "records": records, "aggregates": aggregates}),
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


@bp.route("/api/analysis/save", methods=["POST"])
def save_analysis():
    """Save the full analysis result set as companion files.

    Writes up to four files sharing one sortable base name
    (``<stamp>_<slug>``): ``.prompt.txt``, ``.response.txt``, ``.trace.txt``
    (each skipped when empty) and ``.analysis.md`` (always written). This is
    the same companion-file convention as :func:`routes_common._save_text`.

    Destination: ``<active workspace>/docs/analysis/`` (workspace-relative, so
    it lands in the project being worked on — e.g. ``dev/docs/analysis``).
    Overridable via the ``ANALYSIS_DIR`` env var (an absolute path, or one
    relative to the active workspace). Falls back to ``_RESPONSES_DIR`` only
    when no workspace is active AND no override is set. All path arithmetic
    uses :mod:`pathlib`, so it is identical on Windows and Linux.
    """
    body = request.get_json(silent=True) or {}
    analysis_text = (body.get("analysis") or "").strip()
    if not analysis_text:
        return Response(
            json_dumps({"ok": False, "error": "Empty analysis."}),
            status=400, mimetype="application/json",
        )

    target_dir = _analysis_save_dir()
    if target_dir is None:
        return Response(
            json_dumps({"ok": False, "error": "No workspace active."}),
            status=500, mimetype="application/json",
        )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = body.get("name", "")
        slug = _safe_filename(name[:60]) if name else "analysis"
        base = f"{stamp}_{slug}"

        parts = {
            "prompt": (".prompt.txt", (body.get("prompt") or "").strip()),
            "response": (".response.txt", (body.get("response") or "").strip()),
            "trace": (".trace.txt", (body.get("trace") or "").strip()),
            "analysis": (".analysis.md", analysis_text),
        }
        files: dict[str, str] = {}
        paths: dict[str, str] = {}
        for kind, (suffix, text) in parts.items():
            if not text:
                continue  # skip empty companions; analysis is always present
            path = target_dir / f"{base}{suffix}"
            path.write_text(text, encoding="utf-8")
            files[kind] = path.name
            paths[kind] = str(path)
    except Exception as e:
        logger.warning("Failed to save analysis", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    return Response(
        json_dumps({"ok": True, "base": base, "files": files, "paths": paths}),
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
