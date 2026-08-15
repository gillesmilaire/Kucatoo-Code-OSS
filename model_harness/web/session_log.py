"""
Session event log — append-only JSONL persistence for web sessions.

§2.4 of docs/plan/harness-architecture-opportunities-2026-08-15.md
(pattern: deepseek-harness's event-sourced session log — "model-visible
means logged"; history/resume are derived projections).

Before this, ``ChatSessionStore`` and ``AgentMessageStore`` were purely
in-memory with a 2h TTL — a restart lost direct-chat history and, more
painfully, the agent message history that the resume-after-cap
"Continue" flow depends on. This module makes the STORES derived views:

    ┌─ write path ────────────┐   ┌─ read path ────────────────────┐
    │ store.append_turns(...) │   │ store.get_turns(sid) miss →    │
    │  → memory (as before)   │   │   replay chat_turn events from │
    │  → log.append(sid, ...) │   │   <DATA_DIR>/sessions/*.jsonl │
    └─────────────────────────┘   └────────────────────────────────┘

Event types (see sessions.py for the projections):
  chat_turn        {user_text, assistant_text}   one direct-chat exchange
  agent_messages   {messages: [...]}             agent history snapshot
                                                  (save() REPLACES, so
                                                  the newest event wins)
  session_cleared  {}                            AgentMessageStore.clear

Design rules:
  - **Fail-open**: every log operation is best-effort. A full disk,
    unwritable directory, or corrupt line logs a warning and degrades to
    the pre-§2.4 in-memory behavior — persistence must never break the
    query path (project convention).
  - **Sanitized ids**: session ids come from clients; file names are
    reduced to ``[A-Za-z0-9_-]`` (long ids hashed) — path traversal is
    structurally impossible.
  - **Bounded growth**: per-session files rotate at ``max_file_bytes``
    (``<id>.jsonl`` → ``<id>.1.jsonl`` → ``<id>.2.jsonl``, oldest
    dropped; replay concatenates rotations in order, and the stores'
    tail caps bound what reaches a prompt). A session-count cap evicts
    the least-recently-active logs entirely.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Union

logger = logging.getLogger(__name__)

# OpenAI-function-name-charset-safe subset for session file names.
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")

DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB before rotation
DEFAULT_MAX_SESSIONS = 200                # evict least-recently-active
DEFAULT_KEEP_ROTATIONS = 2                # <id>.1.jsonl, <id>.2.jsonl

# Event types (single source of truth for append/read/projections).
EVENT_CHAT_TURN = "chat_turn"
EVENT_AGENT_MESSAGES = "agent_messages"
EVENT_SESSION_CLEARED = "session_cleared"


def sanitize_session_id(session_id: str) -> str:
    """Map an arbitrary client session id to a safe file stem.

    Unsafe characters become ``_``; ids longer than 64 chars are
    replaced by ``<prefix>_<sha256[:16]>`` (deterministic, collision-
    resistant). Returns ``"_"`` for empty input.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return "_"
    if len(sid) > 64:
        digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:16]
        sid = f"{sid[:16]}_{digest}"
    return _SAFE_ID_RE.sub("_", sid)


class SessionEventLog:
    """Append-only per-session event log under ``base_dir``.

    All methods are fail-open: they log warnings instead of raising, so
    callers can use the log as a write-through side-channel without any
    error handling of their own.
    """

    def __init__(
        self,
        base_dir: Union[str, Path],
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        keep_rotations: int = DEFAULT_KEEP_ROTATIONS,
    ):
        self._dir = Path(base_dir)
        self._max_file_bytes = max_file_bytes
        self._max_sessions = max_sessions
        self._keep_rotations = max(1, keep_rotations)
        self._lock = threading.Lock()
        self._dir.mkdir(parents=True, exist_ok=True)

    # ── paths ────────────────────────────────────────────────────

    def _active_path(self, stem: str) -> Path:
        return self._dir / f"{stem}.jsonl"

    def _rotation_paths(self, stem: str) -> list[Path]:
        return [
            self._dir / f"{stem}.{n}.jsonl"
            for n in range(self._keep_rotations, 0, -1)
        ]

    # ── write path ───────────────────────────────────────────────

    def append(
        self,
        session_id: str,
        event_type: str,
        data: Optional[dict] = None,
    ) -> bool:
        """Append one event for ``session_id``. Returns False on failure
        (never raises)."""
        event = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "type": str(event_type),
            "data": data or {},
        }
        stem = sanitize_session_id(session_id)
        try:
            line = json.dumps(event, ensure_ascii=False, default=str)
            with self._lock:
                path = self._active_path(stem)
                self._rotate_if_needed(path)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                self._enforce_session_cap()
            return True
        except Exception as e:
            logger.warning(
                "Session log append failed for '%s' (non-fatal): %s",
                stem, e,
            )
            return False

    def _rotate_if_needed(self, path: Path) -> None:
        """Rotate when the active file exceeds the size cap.

        Caller holds the lock. ``<id>.N`` is dropped, each younger slot
        shifts up (``<id>.1`` → ``<id>.2``), and the active file becomes
        ``<id>.1``; the next append starts a fresh active file.
        """
        try:
            if (
                not path.exists()
                or path.stat().st_size < self._max_file_bytes
            ):
                return
            stem = path.stem
            # Rotation chain, oldest slot first: [stem.N, ..., stem.1]
            slots = [
                self._dir / f"{stem}.{n}.jsonl"
                for n in range(self._keep_rotations, 0, -1)
            ]
            # Drop the oldest slot, then shift every younger one up.
            if slots[0].exists():
                slots[0].unlink()
            for older, newer in zip(slots[:-1], slots[1:]):
                if newer.exists():
                    newer.replace(older)
            # The active file becomes the newest rotation slot.
            path.replace(slots[-1])
        except Exception as e:
            logger.warning("Session log rotation failed (non-fatal): %s", e)

    def _enforce_session_cap(self) -> None:
        """Evict least-recently-active session logs beyond the cap.

        Caller holds the lock. Best-effort.
        """
        try:
            files = list(self._dir.glob("*.jsonl"))
            if not files:
                return
            # Group by stem so a session's rotations count once.
            newest_by_stem: dict[str, float] = {}
            for f in files:
                stem = f.name.split(".")[0]
                newest_by_stem[stem] = max(
                    newest_by_stem.get(stem, 0.0), f.stat().st_mtime
                )
            if len(newest_by_stem) <= self._max_sessions:
                return
            ordered = sorted(newest_by_stem.items(), key=lambda kv: kv[1])
            excess = ordered[: len(ordered) - self._max_sessions]
            for stem, _mtime in excess:
                for f in self._dir.glob(f"{stem}*.jsonl"):
                    f.unlink(missing_ok=True)
        except Exception as e:
            logger.warning(
                "Session log cap enforcement failed (non-fatal): %s", e
            )

    # ── read path ────────────────────────────────────────────────

    def read(self, session_id: str) -> list[dict]:
        """All events for ``session_id`` in order (rotations first,
        oldest to newest). Corrupt lines are skipped. Returns [] on any
        failure — never raises."""
        stem = sanitize_session_id(session_id)
        events: list[dict] = []
        paths = self._rotation_paths(stem) + [self._active_path(stem)]
        try:
            for path in paths:
                if not path.exists():
                    continue
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            events.append(json.loads(line))
                        except ValueError:
                            logger.debug(
                                "Skipping corrupt session-log line in %s",
                                path,
                            )
            return events
        except Exception as e:
            logger.warning(
                "Session log read failed for '%s' (non-fatal): %s",
                stem, e,
            )
            return events

    def fork(
        self,
        source_session_id: str,
        *,
        boundary: Optional[int] = None,
        new_session_id: Optional[str] = None,
    ) -> str:
        """Fork a session: copy its events into a NEW session id
        (§2.4; pattern: dsh ``ctx.sessions.fork(source, boundary)``).

        ``boundary`` = number of leading events to copy (None = all) —
        "retry from step N" forks at that event count. Returns the new
        session id ("" on any failure — fail-open). The source log is
        never modified.
        """
        import time as _time

        try:
            events = self.read(source_session_id)
            if not events:
                return ""
            if boundary is not None:
                events = events[: max(0, int(boundary))]
            fork_id = new_session_id or (
                f"{source_session_id}-fork-{int(_time.time())}"
            )
            stem = sanitize_session_id(fork_id)
            path = self._active_path(stem)
            with self._lock:
                self._rotate_if_needed(path)
                with open(path, "a", encoding="utf-8") as f:
                    for event in events:
                        event = dict(event)
                        event.setdefault("ts", "")
                        event["forked_from"] = sanitize_session_id(
                            source_session_id
                        )
                        f.write(
                            json.dumps(event, ensure_ascii=False,
                                       default=str) + "\n"
                        )
            return fork_id
        except Exception as e:
            logger.warning(
                "Session fork from '%s' failed (non-fatal): %s",
                source_session_id, e,
            )
            return ""

    def last_active(self, session_id: str) -> float:
        """Most recent mtime across the session's files (epoch seconds;
        0.0 when unknown). Never raises."""
        stem = sanitize_session_id(session_id)
        newest = 0.0
        try:
            for path in self._rotation_paths(stem) + [self._active_path(stem)]:
                if path.exists():
                    newest = max(newest, path.stat().st_mtime)
        except Exception:
            return 0.0
        return newest

    def session_ids(self) -> list[str]:
        """Distinct sanitized stems present on disk (introspection)."""
        try:
            return sorted({f.name.split(".")[0] for f in self._dir.glob("*.jsonl")})
        except Exception:
            return []

    def drop(self, session_id: str) -> bool:
        """Delete every file for ``session_id`` (admin/testing)."""
        stem = sanitize_session_id(session_id)
        try:
            with self._lock:
                removed = False
                for f in self._dir.glob(f"{stem}*.jsonl"):
                    f.unlink(missing_ok=True)
                    removed = True
                return removed
        except Exception as e:
            logger.warning(
                "Session log drop failed for '%s' (non-fatal): %s", stem, e
            )
            return False


__all__ = [
    "DEFAULT_KEEP_ROTATIONS",
    "DEFAULT_MAX_FILE_BYTES",
    "DEFAULT_MAX_SESSIONS",
    "EVENT_AGENT_MESSAGES",
    "EVENT_CHAT_TURN",
    "EVENT_SESSION_CLEARED",
    "SessionEventLog",
    "sanitize_session_id",
]
