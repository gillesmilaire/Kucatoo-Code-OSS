"""
Permission / question request registry for interactive agent runs.

When an agent (running on the harness's background asyncio loop) hits a
confirmation-gated tool, or a PLAN-mode agent calls ``ask_user``, the run
must pause until the user responds. This module owns the rendezvous:

  1. The agent-side handler calls ``create(...)`` and gets a ``request_id``;
     the web layer emits an SSE ``permission_request`` / ``question`` event
     carrying that id, then blocks on ``wait(request_id, timeout)`` — via
     ``asyncio.to_thread`` so the background loop itself is never blocked.
  2. The browser answers through ``POST /api/permissions/respond``, which
     calls ``respond(request_id, payload)``; that sets the threading.Event
     and releases the waiter.

Entries are in-memory only (single-process app) and are removed when they
are answered, time out, or are cancelled.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

# How long an agent run waits for a user response before treating the
# request as denied/unanswered.
DEFAULT_TIMEOUT_SEC = 300.0


class PermissionManager:
    """Thread-safe registry of pending permission/question requests.

    Each pending entry is a dict::

        {
            "kind":    "permission" | "question",
            "action":  str,           # tool name / "ask_user"
            "detail":  Any,           # arguments or question text
            "choices": list[str] | None,
            "multi":   bool,
            "event":   threading.Event,
            "result":  dict | None,   # payload from respond()
        }
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}

    def create(
        self,
        *,
        kind: str,
        action: str,
        detail: Any = None,
        choices: Optional[list[str]] = None,
        multi: bool = False,
    ) -> str:
        """Register a pending request and return its ``request_id``."""
        request_id = uuid.uuid4().hex
        with self._lock:
            self._pending[request_id] = {
                "kind": kind,
                "action": action,
                "detail": detail,
                "choices": choices,
                "multi": multi,
                "event": threading.Event(),
                "result": None,
            }
        logger.debug("Permission request created: %s (%s/%s)", request_id, kind, action)
        return request_id

    def wait(self, request_id: str, timeout: float = DEFAULT_TIMEOUT_SEC) -> Optional[dict]:
        """Block until the request is answered, cancelled, or times out.

        Returns:
            The payload dict passed to :meth:`respond`, or None on timeout,
            cancellation, or an unknown id. The entry is consumed: a
            completed wait removes it from the registry.
        """
        with self._lock:
            entry = self._pending.get(request_id)
        if entry is None:
            return None
        if not entry["event"].wait(timeout):
            with self._lock:
                self._pending.pop(request_id, None)
            logger.info("Permission request %s timed out after %.0fs", request_id, timeout)
            return None
        with self._lock:
            self._pending.pop(request_id, None)
        return entry["result"]

    def respond(self, request_id: str, payload: dict) -> bool:
        """Deliver a response to a pending request.

        Returns:
            True if the request existed and its waiter was released;
            False for unknown/expired ids.
        """
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return False
            entry["result"] = payload
            entry["event"].set()
            return True

    def cancel_all(self) -> int:
        """Release every pending waiter with no result (shutdown helper).

        Returns:
            The number of requests cancelled.
        """
        with self._lock:
            entries = list(self._pending.values())
            self._pending.clear()
        for entry in entries:
            entry["event"].set()
        if entries:
            logger.info("Cancelled %d pending permission requests", len(entries))
        return len(entries)

    def pending_count(self) -> int:
        """Number of requests currently waiting for a response."""
        with self._lock:
            return len(self._pending)


# Module-level singleton, imported by routes.py. Same pattern as
# web.runtime: state is process-local and created lazily by use.
permission_manager = PermissionManager()


class LiveAgentRegistry:
    """Thread-safe registry of currently-running agent objects by session.

    ``POST /api/agent/auto-approve`` uses it to flip
    ``agent.auto_confirm_tools`` on the live agent mid-run — the agent
    reads that attribute at every tool call, so the change takes effect
    on the next confirmation-gated call. Entries are registered when a
    run starts and removed in a ``finally`` when it ends.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._agents: dict[str, Any] = {}

    def register(self, session_id: str, agent: Any) -> None:
        """Register the live agent for ``session_id`` (overwrites any stale entry)."""
        with self._lock:
            self._agents[session_id] = agent

    def unregister(self, session_id: str) -> None:
        """Remove the entry for ``session_id`` (no-op when absent)."""
        with self._lock:
            self._agents.pop(session_id, None)

    def get(self, session_id: str) -> Any:
        """Return the live agent for ``session_id``, or None."""
        with self._lock:
            return self._agents.get(session_id)


# Module-level singleton, same pattern as permission_manager above.
live_agent_runs = LiveAgentRegistry()
