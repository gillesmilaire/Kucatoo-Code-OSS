"""
Direct-chat session store — server-side conversation history.

Holds the last N user/assistant turns per ``session_id`` so successive
direct-mode prompts (``POST /api/query`` without ``use_agent``) see the
conversation so far. In-memory and per-process (a restart starts fresh);
sessions idle longer than the TTL are evicted lazily on access.

The web layer runs Flask with ``threaded=True`` and bridges to a
background asyncio loop, so access is guarded by a simple lock.
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

DEFAULT_MAX_TURNS = 20
DEFAULT_TTL_SEC = 2 * 60 * 60  # 2 h idle expiry

_default_store: "ChatSessionStore | None" = None


class ChatSessionStore:
    """Ordered per-session turn lists with a tail cap and idle expiry."""

    def __init__(
        self,
        max_turns: int = DEFAULT_MAX_TURNS,
        ttl_sec: float = DEFAULT_TTL_SEC,
    ):
        self.max_turns = max_turns
        self.ttl_sec = ttl_sec
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get_turns(self, session_id: str) -> list[dict]:
        """Return a copy of the session's turns ([] if unknown/expired)."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return []
            if time.time() - entry["touched"] > self.ttl_sec:
                del self._sessions[session_id]
                return []
            entry["touched"] = time.time()
            return list(entry["turns"])

    def append_turns(
        self,
        session_id: str,
        user_text: str,
        assistant_text: str,
        *,
        max_turns: int | None = None,
    ) -> None:
        """Append one user+assistant exchange, keeping the newest N turns."""
        cap = max_turns if max_turns is not None else self.max_turns
        with self._lock:
            entry = self._sessions.setdefault(
                session_id, {"turns": [], "touched": 0.0}
            )
            entry["touched"] = time.time()
            entry["turns"].append({"role": "user", "content": user_text})
            entry["turns"].append(
                {"role": "assistant", "content": assistant_text}
            )
            if len(entry["turns"]) > cap:
                entry["turns"] = entry["turns"][-cap:]


def get_session_store() -> ChatSessionStore:
    """Shared process-wide store (lazy singleton)."""
    global _default_store
    if _default_store is None:
        _default_store = ChatSessionStore()
    return _default_store


# ── Agent message-history store ──────────────────────────────────────


_default_agent_store: "AgentMessageStore | None" = None


class AgentMessageStore:
    """Persisted agent conversation history, keyed by ``session_id``.

    Agent runs are normally single-shot: each ``POST /api/query`` with
    ``use_agent`` builds a fresh message list. This store captures the
    agent's full message history at run end so a stopped run (step /
    token / time cap) can be RESUMED: the Continue button re-creates an
    agent seeded with this history instead of starting over, preserving
    the run's context across the stop/resume boundary.

    Same in-memory / TTL / lock discipline as ChatSessionStore above.
    """

    def __init__(self, ttl_sec: float = DEFAULT_TTL_SEC):
        self.ttl_sec = ttl_sec
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def save(self, session_id: str, messages: list[dict]) -> None:
        """Replace the stored history for ``session_id``."""
        with self._lock:
            self._sessions[session_id] = {
                "messages": list(messages),
                "touched": time.time(),
            }

    def load(self, session_id: str) -> list[dict] | None:
        """Return a copy of the stored history (None if unknown/expired)."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return None
            if time.time() - entry["touched"] > self.ttl_sec:
                del self._sessions[session_id]
                return None
            entry["touched"] = time.time()
            return list(entry["messages"])

    def clear(self, session_id: str) -> None:
        """Drop the stored history for one session."""
        with self._lock:
            self._sessions.pop(session_id, None)


def get_agent_message_store() -> AgentMessageStore:
    """Shared process-wide store (lazy singleton)."""
    global _default_agent_store
    if _default_agent_store is None:
        _default_agent_store = AgentMessageStore()
    return _default_agent_store


# ── Trace-analysis session store ─────────────────────────────────────

# Fallback model when a session has no state yet and the user has no
# saved preference (settings file). Registered in core/config.py.
DEFAULT_ANALYSIS_MODEL = "deepseek-v4-flash"

_default_trace_store: "TraceAnalysisStore | None" = None


class TraceAnalysisStore:
    """Server-side state for the "analyze trace with AI" panel.

    Holds, per ``session_id``: the trace file under discussion, the
    model in use, and the conversation messages — so a page reload (or
    a follow-up question that only sends the new question text) picks
    up where the analysis left off. Same in-memory/TTL/lock discipline
    as ChatSessionStore above.
    """

    def __init__(self, ttl_sec: float = DEFAULT_TTL_SEC):
        self.ttl_sec = ttl_sec
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get_state(self, session_id: str) -> dict | None:
        """Return a copy of the session state (None if unknown/expired)."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return None
            if time.time() - entry["touched"] > self.ttl_sec:
                del self._sessions[session_id]
                return None
            entry["touched"] = time.time()
            return {
                "trace_path": entry["trace_path"],
                "model_id": entry["model_id"],
                "messages": list(entry["messages"]),
                # Analysis-panel subjects beyond traces ("response" /
                # "series") carry a kind and the assembled baseline context.
                "kind": entry.get("kind", "trace"),
                "context": entry.get("context", ""),
            }

    def set_state(
        self,
        session_id: str,
        *,
        trace_path: str,
        model_id: str,
        messages: list[dict],
        kind: str = "trace",
        context: str = "",
    ) -> None:
        """Create or replace the session state (e.g. a fresh analysis)."""
        with self._lock:
            self._sessions[session_id] = {
                "trace_path": trace_path,
                "model_id": model_id,
                "messages": list(messages),
                "kind": kind,
                "context": context,
                "touched": time.time(),
            }

    def append_exchange(
        self,
        session_id: str,
        question: str,
        answer: str,
    ) -> None:
        """Append a Q&A exchange to an existing session's messages."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return
            entry["touched"] = time.time()
            entry["messages"].append({"role": "user", "content": question})
            entry["messages"].append({"role": "assistant", "content": answer})

    def get_model(self, session_id: str) -> str | None:
        """The session's model, or None when no state exists."""
        state = self.get_state(session_id)
        return state["model_id"] if state else None

    def set_model(self, session_id: str, model_id: str) -> None:
        """Update the model on an existing session (UI select changed)."""
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry["touched"] = time.time()
                entry["model_id"] = model_id


def get_trace_analysis_store() -> TraceAnalysisStore:
    """Shared process-wide store (lazy singleton)."""
    global _default_trace_store
    if _default_trace_store is None:
        _default_trace_store = TraceAnalysisStore()
    return _default_trace_store


__all__ = [
    "AgentMessageStore",
    "ChatSessionStore",
    "DEFAULT_ANALYSIS_MODEL",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TTL_SEC",
    "TraceAnalysisStore",
    "get_agent_message_store",
    "get_session_store",
    "get_trace_analysis_store",
]
