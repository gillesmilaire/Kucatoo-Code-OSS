"""
Context Compaction (Phase D) — shrink agent conversation history before it
exceeds the model's context window.

Agent loops append to their ``messages`` list unboundedly; when the
estimated token count crosses ``threshold * max_context_window`` the oldest
messages (after the system prompt) are replaced by a single summary
message, keeping the most recent ``keep_recent`` messages verbatim.

The summary is produced by a cheap configured model via an injected
``summarize`` callable; when no model is available (or the call fails) a
deterministic digest with truncated tool outputs is used instead, so
compaction works fully offline and never blocks the agent loop.

This module is message-list shaped, deliberately separate from
``MemoryManager.summarize_context`` (which is memory-store shaped and used
by workflows/skills).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from model_harness.memory.dtos import estimate_tokens

logger = logging.getLogger(__name__)


# Prompt style follows LTMStore._summarize (memory/ltm.py).
SUMMARY_PROMPT = (
    "Summarize the following agent conversation history into a concise "
    "representation that preserves all key facts, decisions, tool results, "
    "and outcomes needed to continue the task:\n\n"
    "{transcript}\n\n"
    "Summary:"
)

# Prefix marking the replacement message so the model (and logs) can tell
# it apart from a real user turn.
SUMMARY_MESSAGE_PREFIX = (
    "[Context compacted — summary of the earlier conversation]"
)

# Approximate per-message overhead for role/formatting tokens.
_MESSAGE_OVERHEAD = 4

# Transcript/digest caps (chars), mirroring LTMStore._summarize's 8000.
_TRANSCRIPT_MAX_CHARS = 8000
_DIGEST_MAX_CHARS = 4000
_DIGEST_TOOL_CHARS = 300
_DIGEST_OTHER_CHARS = 500

# An async callable turning a transcript into a summary, or None when the
# summarization model is unavailable/failed (triggers the fallback).
SummarizeFn = Callable[[str], Awaitable[Optional[str]]]


def estimate_messages_tokens(messages: list[dict]) -> int:
    """Estimate the total token count of a chat messages array.

    Reuses ``memory/dtos.py:estimate_tokens`` per message and adds a small
    per-message overhead for role/formatting tokens. Handles plain-string
    content, OpenAI multipart content parts (vision messages), and
    serialized ``tool_calls``.
    """
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            # Multipart content: count the text parts only.
            content = " ".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        total += estimate_tokens(str(content or "")) + _MESSAGE_OVERHEAD
        tool_calls = msg.get("tool_calls")
        if tool_calls:
            total += estimate_tokens(
                json.dumps(tool_calls, ensure_ascii=False, default=str)
            )
    return total


@dataclass
class CompactionResult:
    """Outcome of a ``maybe_compact`` call."""

    messages: list[dict] = field(default_factory=list)
    compacted: bool = False
    before_tokens: int = 0
    after_tokens: int = 0
    method: str = ""  # "summary" | "truncation" when compacted
    removed_messages: int = 0


def _format_transcript(messages: list[dict]) -> str:
    """Render messages as a ``role: content`` transcript for summarization."""
    lines = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        line = f"{role}: {content or ''}"
        if msg.get("tool_calls"):
            line += (
                "\n  tool_calls: "
                + json.dumps(msg["tool_calls"], ensure_ascii=False, default=str)
            )
        lines.append(line)
    return "\n".join(lines)[:_TRANSCRIPT_MAX_CHARS]


def _deterministic_digest(messages: list[dict]) -> str:
    """Fallback summary: truncated rendering of the dropped messages.

    Tool outputs (the usual context hogs) are truncated hardest; the whole
    digest is capped so the fallback still guarantees a shrink.
    """
    lines = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        content = str(content or "")
        limit = _DIGEST_TOOL_CHARS if role == "tool" else _DIGEST_OTHER_CHARS
        if len(content) > limit:
            content = content[:limit] + "… [truncated]"
        lines.append(f"{role}: {content}")
    digest = "\n".join(lines)
    if len(digest) > _DIGEST_MAX_CHARS:
        digest = digest[:_DIGEST_MAX_CHARS] + "\n… [truncated]"
    return digest


async def maybe_compact(
    messages: list[dict],
    model_max_context: int,
    *,
    threshold: float = 0.8,
    keep_recent: int = 6,
    summarize: Optional[SummarizeFn] = None,
) -> CompactionResult:
    """Compact ``messages`` when they approach the model's context window.

    When the estimated token count exceeds ``threshold * model_max_context``
    the oldest messages (after any leading system prompt) are replaced by a
    single summary message; the most recent ``keep_recent`` messages are
    kept verbatim. The summary comes from the injected ``summarize``
    callable (a cheap configured model); when it is absent or returns None,
    a deterministic digest with truncated tool outputs is used instead.

    Args:
        messages: Chat messages array (system, user, assistant, tool).
        model_max_context: Context window of the model in use; <= 0 means
            unknown and disables compaction.
        threshold: Fraction of the window that triggers compaction.
        keep_recent: Number of trailing messages kept verbatim. The cut
            point is moved back when it would separate a tool result from
            its assistant tool-call message.
        summarize: Optional async callable producing the summary text.

    Returns:
        A CompactionResult; ``compacted`` is False (and ``messages`` is a
        shallow copy of the input) when no compaction was needed/possible.
    """
    before = estimate_messages_tokens(messages)
    unchanged = CompactionResult(
        messages=list(messages),
        compacted=False,
        before_tokens=before,
        after_tokens=before,
    )
    if not messages or model_max_context <= 0:
        return unchanged
    if before <= threshold * model_max_context:
        return unchanged

    # Preserve any leading system prompt(s) verbatim.
    rest = list(messages)
    system: list[dict] = []
    while rest and rest[0].get("role") == "system":
        system.append(rest.pop(0))

    if len(rest) <= keep_recent:
        return unchanged  # nothing old enough to drop

    start = max(0, len(rest) - keep_recent)
    # Don't separate a tool result from its assistant tool-call message.
    while start > 0 and rest[start].get("role") == "tool":
        start -= 1

    middle, recent = rest[:start], rest[start:]
    if not middle:
        return unchanged

    summary: Optional[str] = None
    if summarize is not None:
        try:
            summary = await summarize(_format_transcript(middle))
        except Exception as e:
            logger.warning("Compaction summarization failed: %s", e)
            summary = None

    if summary:
        method = "summary"
        body = summary.strip()
    else:
        method = "truncation"
        body = _deterministic_digest(middle)

    summary_message = {
        "role": "user",
        "content": f"{SUMMARY_MESSAGE_PREFIX}\n{body}",
    }
    new_messages = system + [summary_message] + recent
    after = estimate_messages_tokens(new_messages)

    return CompactionResult(
        messages=new_messages,
        compacted=True,
        before_tokens=before,
        after_tokens=after,
        method=method,
        removed_messages=len(middle),
    )
