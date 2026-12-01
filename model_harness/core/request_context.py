"""Request-scoped original user question for provider tool calls.

DeepSeek Search accepts ``ori_question``. The query stream records the exact
user prompt here so a reformulated agent search can retain that context. Auth
clears the value at request boundaries, and the stream wrapper clears it in
``finally`` so abandoned streams and reused worker threads cannot leak it into
another user's work.
"""

from __future__ import annotations

import contextvars
from typing import Optional

_QUESTION: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "kucatoo_current_question", default=None
)


def set_current_question(question: Optional[str]) -> None:
    text = (question or "").strip()
    _QUESTION.set(text or None)


def get_current_question() -> Optional[str]:
    return _QUESTION.get()


def clear_current_question() -> None:
    _QUESTION.set(None)


__all__ = [
    "clear_current_question",
    "get_current_question",
    "set_current_question",
]
