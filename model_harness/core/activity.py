"""Task-local, fail-open activity notifications for live progress displays.

Providers and agents call :func:`emit`; the web stream installs a sink around
one HTTP query. A ContextVar keeps concurrent runs isolated without threading a
callback through every provider constructor.
"""
from __future__ import annotations

import contextvars
import time
from collections.abc import Callable

from model_harness.core.redaction import redact_text

_SINK: contextvars.ContextVar[Callable[[dict], None] | None] = \
    contextvars.ContextVar("query_activity_sink", default=None)


def set_sink(sink: Callable[[dict], None]):
    """Install this query's sink and return its reset token."""
    return _SINK.set(sink)


def reset_sink(token) -> None:
    _SINK.reset(token)


def _clean(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


def emit(event: str, **data) -> None:
    """Best-effort event delivery; diagnostics must never break a model call."""
    try:
        sink = _SINK.get()
        if sink is not None:
            sink({"event": event, "data": _clean(dict(data)), "ts": time.time()})
    except Exception:  # noqa: BLE001 — instrumentation is always fail-open
        pass
