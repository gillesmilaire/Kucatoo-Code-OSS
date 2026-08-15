"""
Direct-chat session store — server-side conversation history.

Holds the last N user/assistant turns per ``session_id`` so successive
direct-mode prompts (``POST /api/query`` without ``use_agent``) see the
conversation so far. Sessions idle longer than the TTL are evicted
lazily on access.

Since 2026-08-15 (§2.4 of the opportunities plan) the stores are
**derived views over an append-only session event log**
(``session_log.SessionEventLog``, ``<DATA_DIR>/sessions/*.jsonl``):
writes go to memory (as before) AND through to the log; a read for a
session not in memory replays the log — so a restart no longer loses
direct-chat history or the agent message history the resume-after-cap
"Continue" flow depends on. The log is optional: stores built without
one (``event_log=None``, the default for direct construction) behave
exactly as the pre-§2.4 in-memory stores. Every log operation is
fail-open — persistence problems degrade to in-memory behavior, never
into the query path.

The web layer runs Flask with ``threaded=True`` and bridges to a
background asyncio loop, so access is guarded by a simple lock.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from model_harness.web.session_log import (
    EVENT_AGENT_MESSAGES,
    EVENT_CHAT_TURN,
    EVENT_SESSION_CLEARED,
    SessionEventLog,
)

DEFAULT_MAX_TURNS = 20
DEFAULT_TTL_SEC = 2 * 60 * 60  # 2 h idle expiry

_default_store: "ChatSessionStore | None" = None


class ChatSessionStore:
    """Ordered per-session turn lists with a tail cap and idle expiry.

    Args:
        max_turns: Newest N messages kept per session.
        ttl_sec: Idle expiry (memory entries and replayed logs alike).
        event_log: Optional write-through event log; enables replay of
            sessions not in memory (survives restarts).
    """

    def __init__(
        self,
        max_turns: int = DEFAULT_MAX_TURNS,
        ttl_sec: float = DEFAULT_TTL_SEC,
        event_log: Optional[SessionEventLog] = None,
    ):
        self.max_turns = max_turns
        self.ttl_sec = ttl_sec
        self.event_log = event_log
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get_turns(self, session_id: str) -> list[dict]:
        """Return a copy of the session's turns ([] if unknown/expired).

        Unknown to memory but present in the event log → replayed (§2.4),
        honoring the TTL via the log's last-modified time.
        """
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                turns = self._replay_turns(session_id)
                if not turns:
                    return []
                # Cache the replayed view; touched seeded from the log's
                # mtime so the idle TTL measures real inactivity.
                entry = self._sessions[session_id] = {
                    "turns": turns[-self.max_turns:],
                    "touched": self._log_last_active(session_id),
                }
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
        if self.event_log is not None:
            self.event_log.append(
                session_id,
                EVENT_CHAT_TURN,
                {"user_text": user_text, "assistant_text": assistant_text},
            )

    # ── log replay (§2.4) ────────────────────────────────────────

    def _replay_turns(self, session_id: str) -> list[dict]:
        """Project chat turns from the event log ([] when unavailable)."""
        if self.event_log is None:
            return []
        turns: list[dict] = []
        for event in self.event_log.read(session_id):
            if event.get("type") != EVENT_CHAT_TURN:
                continue
            data = event.get("data") or {}
            turns.append({"role": "user", "content": data.get("user_text", "")})
            turns.append(
                {"role": "assistant", "content": data.get("assistant_text", "")}
            )
        return turns

    def _log_last_active(self, session_id: str) -> float:
        if self.event_log is None:
            return 0.0
        mtime = self.event_log.last_active(session_id)
        return mtime if mtime > 0 else time.time()


def get_session_store() -> ChatSessionStore:
    """Shared process-wide store (lazy singleton).

    Pure in-memory unless :func:`init_session_stores` wired an event log
    at app startup (app.create_app does, from DATA_DIR)."""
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
    the run's context across the stop/resume boundary — and, with an
    event log attached, across server restarts (§2.4).

    Same lock discipline as ChatSessionStore.
    """

    def __init__(
        self,
        ttl_sec: float = DEFAULT_TTL_SEC,
        event_log: Optional[SessionEventLog] = None,
    ):
        self.ttl_sec = ttl_sec
        self.event_log = event_log
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def save(self, session_id: str, messages: list[dict]) -> None:
        """Replace the stored history for ``session_id``."""
        with self._lock:
            self._sessions[session_id] = {
                "messages": list(messages),
                "touched": time.time(),
            }
        if self.event_log is not None:
            # Snapshot semantics: save() REPLACES, so the newest
            # agent_messages event wins on replay.
            self.event_log.append(
                session_id,
                EVENT_AGENT_MESSAGES,
                {"messages": list(messages)},
            )

    def load(self, session_id: str) -> list[dict] | None:
        """Return a copy of the stored history (None if unknown/expired).

        Unknown to memory but present in the event log → replayed: the
        newest ``agent_messages`` event wins, unless a later
        ``session_cleared`` event dropped it.
        """
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                messages, last_active = self._replay_messages(session_id)
                if messages is None:
                    return None
                entry = self._sessions[session_id] = {
                    "messages": messages,
                    "touched": last_active if last_active > 0 else time.time(),
                }
            if time.time() - entry["touched"] > self.ttl_sec:
                del self._sessions[session_id]
                return None
            entry["touched"] = time.time()
            return list(entry["messages"])

    def clear(self, session_id: str) -> None:
        """Drop the stored history for one session."""
        with self._lock:
            self._sessions.pop(session_id, None)
        if self.event_log is not None:
            self.event_log.append(session_id, EVENT_SESSION_CLEARED, {})

    # ── log replay (§2.4) ────────────────────────────────────────

    def _replay_messages(
        self, session_id: str
    ) -> tuple[list[dict] | None, float]:
        """Project the newest agent history from the event log.

        Returns (messages, last_active_mtime); (None, 0.0) when the log
        holds nothing (or no log is attached).
        """
        if self.event_log is None:
            return None, 0.0
        messages: list[dict] | None = None
        found = False
        for event in self.event_log.read(session_id):
            if event.get("type") == EVENT_AGENT_MESSAGES:
                messages = list((event.get("data") or {}).get("messages") or [])
                found = True
            elif event.get("type") == EVENT_SESSION_CLEARED:
                messages = None
                found = True
        if not found:
            return None, 0.0
        return messages, self.event_log.last_active(session_id)


def get_agent_message_store() -> AgentMessageStore:
    """Shared process-wide store (lazy singleton; see get_session_store)."""
    global _default_agent_store
    if _default_agent_store is None:
        _default_agent_store = AgentMessageStore()
    return _default_agent_store


def init_session_stores(
    data_dir: Path | str,
    *,
    enabled: bool | None = None,
) -> SessionEventLog | None:
    """Wire the process-wide session stores to an event log.

    Called once at app startup (``create_app``) with the resolved
    DATA_DIR; the shared ``get_session_store()`` /
    ``get_agent_message_store()`` singletons are rebuilt write-through +
    replayable. ``enabled`` defaults to the ``SESSION_LOG_ENABLED`` env
    var (default ON). Returns the log (or None when disabled) for
    callers that want to introspect it.

    Replaces any previously-created singletons; existing direct
    constructions of the store classes are unaffected.
    """
    global _default_store, _default_agent_store
    import os as _os

    if enabled is None:
        enabled = _os.environ.get("SESSION_LOG_ENABLED", "").strip().lower() \
            not in ("0", "false", "no", "off")
    log: Optional[SessionEventLog] = None
    if enabled:
        log = SessionEventLog(Path(data_dir) / "sessions")
        logger.info(
            "Session event log enabled at %s (sessions survive restarts)",
            log._dir,
        )
    _default_store = ChatSessionStore(event_log=log)
    _default_agent_store = AgentMessageStore(event_log=log)
    return log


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
    "init_session_stores",
]
