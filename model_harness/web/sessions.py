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


__all__ = [
    "ChatSessionStore",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TTL_SEC",
    "get_session_store",
]
