"""
SSE (Server-Sent Events) helpers.

Wire protocol (kept identical to the Kucatoo-Kimi-Code frontend so the
existing ``app.js`` parser works unchanged):

    data: {"event": "<type>", "data": <payload>}\n\n

Event types:
    content   — data is a string text delta
    reasoning — data is a string reasoning/thinking delta (Kimi/DeepSeek
        reasoning_content, MiniMax reasoning_details), emitted in real time
        as the model thinks, before/interleaved with content. Direct mode
        only; the frontend renders it as a collapsible "Thinking" block.
    thought   — data is a string (agent reasoning)
    tool_call — data is a dict (tool name + args)
    step      — data is an AgentStep dict
    done      — data is {tokens, elapsed, estimated, ...}
    error     — data is a string message
    permission_request — data is {request_id, action, detail}; emitted when
        an agent hits a confirmation-gated tool. The run pauses until the
        client POSTs {request_id, approved} to /api/permissions/respond
        (denial/timeout ~300s feeds "User denied <action>" back to the agent).
    question  — data is {request_id, text, choices, multi}; emitted when a
        PLAN-mode agent calls ask_user. The client answers via
        POST /api/permissions/respond with {request_id, answer}.

Every event is a single ``data:`` line terminated by ``\\n\\n``. No ``event:``
field-name lines are used (the frontend parses purely on ``data:`` + JSON).
"""

from __future__ import annotations

import json
from typing import Any


def sse_event(event: str, data: Any) -> str:
    """Format one SSE event as a ``data: {...}\\n\\n`` string.

    The payload is always ``{"event": <event>, "data": <data>}``, JSON-encoded
    with a lenient default (so non-JSON-native values like sets or datetimes
    degrade to ``str()`` rather than raising).
    """
    payload = {"event": event, "data": data}
    return "data: " + json.dumps(payload, default=_json_default) + "\n\n"


def _json_default(obj: Any) -> Any:
    """Best-effort JSON fallback for non-native types in tool/skill output.

    Tool output (``ToolExecutionResult.output``) is ``Any`` and may contain
    arbitrary objects. Rather than 500, degrade to a string representation.
    """
    if isinstance(obj, set):
        return list(obj)
    try:
        import datetime
        if isinstance(obj, (datetime.datetime, datetime.date)):
            return obj.isoformat()
    except Exception:
        pass
    return str(obj)


def json_dumps(obj: Any, **kwargs: Any) -> str:
    """``json.dumps`` with the same lenient default as :func:`sse_event`.

    Extra kwargs (e.g. ``indent=2``) are forwarded to ``json.dumps``.
    """
    return json.dumps(obj, default=_json_default, **kwargs)


def jsonify_safe(obj: Any) -> Any:
    """Recursively coerce ``obj`` into JSON-native types.

    Used before ``json.dumps`` when the structure may contain dataclasses,
    enums, or other non-native leaf values (e.g. nested AgentStep dicts that
    have already been ``to_dict()``-ed but may still carry enum objects).
    """
    import dataclasses
    from enum import Enum
    import datetime

    def conv(v: Any) -> Any:
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, Enum):
            return v.value
        if isinstance(v, (datetime.datetime, datetime.date)):
            return v.isoformat()
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            return {k: conv(val) for k, val in dataclasses.asdict(v).items()}
            # note: many DTOs ship a hand-written to_dict(); prefer that:
        if hasattr(v, "to_dict") and callable(v.to_dict):
            try:
                return conv(v.to_dict())
            except Exception:
                pass
        if isinstance(v, dict):
            return {k: conv(val) for k, val in v.items()}
        if isinstance(v, (list, tuple, set)):
            return [conv(x) for x in v]
        return str(v)

    return conv(obj)


# Standard headers for an SSE response. ``X-Accel-Buffering: no`` is essential
# behind nginx — without it, the reverse proxy buffers the stream and the
# client sees nothing until the buffer fills or the request ends.
# NOTE: no ``Connection`` header here — it is a hop-by-hop header that WSGI
# applications must NOT set (PEP 3333); waitress 3.x raises on it, which
# surfaced as a 500 on /api/query. The server manages the connection itself.
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}
