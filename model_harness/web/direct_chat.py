"""Direct-mode chat streaming — system-block assembly (SkillDAG enrichment, bounded memory recall, context files, history) and the direct stream generator (S4.3 split; moved verbatim)."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any

from flask import Response, g, has_request_context, jsonify, request, stream_with_context

from model_harness import feature_flags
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
)
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

from model_harness.web.query_gates import (  # noqa: E402
    _history_workspace,
    _stats_model_settings,
)

# Fix 8 (2026-09-04): internal-protocol leakage in direct-mode answers
# (leaked <｜tool_calls｜> markup, "[TOOL RESULT]" narration) must never
# reach the customer's screen or the persisted history.
from model_harness.agents.base import BaseAgent  # noqa: E402
from model_harness.web.agent_runs import _sanitize_output  # noqa: E402

logger = logging.getLogger(__name__)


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
            flag = feature_flags.get_flag("memory_recall_enabled")
            if flag is not None:
                recall_on = flag
            else:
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
                        queue.put_nowait(("content", chunk))
            except HarnessError as exc:
                queue.put_nowait(("__error__", exc.message))
            except Exception as exc:
                queue.put_nowait(("__error__", str(exc)))
            finally:
                queue.put_nowait(None)  # sentinel: stream finished

        pump_task = asyncio.ensure_future(pump())
        try:
            # Fix 8: line-buffered, sanitized content emission. Chunks are
            # token-sized, so internal-protocol leakage must be caught at
            # line granularity — a full line is held until its newline
            # arrives, sanitized, then emitted (the UI just sees content
            # events, so the buffering is invisible).
            line_buf = ""
            while True:
                item = await queue.get()
                if item is None:
                    if line_buf.strip():
                        clean = _sanitize_output(
                            line_buf, BaseAgent._strip_leaked_markup
                        )
                        if clean:
                            collected.append(clean)
                            yield sse_event("content", clean)
                    break
                kind, payload = item
                if kind == "__error__":
                    yield sse_event("error", payload)
                    return
                if kind == "content":
                    line_buf += payload
                    while "\n" in line_buf:
                        line, line_buf = line_buf.split("\n", 1)
                        clean = _sanitize_output(
                            line, BaseAgent._strip_leaked_markup
                        )
                        if clean:
                            collected.append(clean + "\n")
                            yield sse_event("content", clean + "\n")
                    continue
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
    # Hosted trial accounting: charge the run's cost as credits against
    # the trial budget (1 credit = $0.01; cost is cache-aware).
    if has_request_context() and getattr(g, "trial_user_id", None):
        clients_store.record_trial_credits(g.trial_user_id, cost)
    # Subscriber shared-key accounting: charge the mesh-reported cost
    # against the tier's dollar budget (cache-aware — the mesh cost is
    # the real spend, not the sticker estimate).
    if has_request_context() and getattr(g, "subscriber_shared", None):
        clients_store.record_subscriber_cost(g.clerk_user_id, cost)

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
