"""SSE bridge for POST /api/query — the sync Flask response that pumps an async generator through the runtime (S4.3 split; moved verbatim from routes_query.py)."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any

from flask import Response, g, has_request_context, jsonify, request, stream_with_context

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

from model_harness.web.query_gates import _build_context_block  # noqa: E402

from model_harness.web.direct_chat import _direct_stream_async  # noqa: E402
from model_harness.web.agent_runs import _agent_run_async  # noqa: E402

logger = logging.getLogger(__name__)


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

    # Re-establish BYOK provider-key overrides for the streamed generator.
    # teardown_request clears the request-scoped user_keys contextvar BEFORE
    # Flask streams the response (stream_with_context preserves only the Flask
    # request context, not our contextvar), so reload from g.clerk_user_id —
    # which stream_with_context keeps alive — before the async mesh runs.
    if has_request_context() and getattr(g, "clerk_user_id", None):
        from model_harness.core import user_keys

        _byok_ov = clients_store.get_subscriber_overrides(g.clerk_user_id)
        if _byok_ov:
            user_keys.set_user_key_overrides(_byok_ov)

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
        from model_harness.core import user_keys as _uk
        logger.warning("BYOK-QSTREAM: overrides=%s", _uk.user_key_overrides_active())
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
