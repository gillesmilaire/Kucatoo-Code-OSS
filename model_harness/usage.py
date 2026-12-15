"""Persistent, content-free provider usage events for CLI reporting."""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import filelock

MAX_READ_RECORDS = 10000


class UsageLog:
    """Append and filter token/latency events without storing model content."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock_path = str(self.path) + ".lock"

    def record(
        self,
        *,
        workspace: str,
        session_id: str,
        provider: str,
        model_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        duration_ms: float,
    ) -> dict[str, Any]:
        """Append one usage event atomically enough for local CLI processes."""
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "workspace": str(Path(workspace).expanduser().resolve()),
            "session_id": str(session_id),
            "provider": str(provider),
            "model_id": str(model_id),
            "prompt_tokens": max(0, int(prompt_tokens or 0)),
            "completion_tokens": max(0, int(completion_tokens or 0)),
            "total_tokens": max(0, int(prompt_tokens or 0))
                            + max(0, int(completion_tokens or 0)),
            "duration_ms": max(0.0, float(duration_ms or 0.0)),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with filelock.FileLock(self.lock_path, timeout=10):
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def read(
        self,
        *,
        workspace: str | None = None,
        session_id: str | None = None,
        model_id: str | None = None,
        limit: int = MAX_READ_RECORDS,
    ) -> list[dict[str, Any]]:
        """Read newest matching events; malformed historical lines are skipped."""
        if not self.path.exists():
            return []
        workspace_filter = (str(Path(workspace).expanduser().resolve())
                            if workspace else None)
        cap = min(max(1, int(limit)), MAX_READ_RECORDS)
        events = deque(maxlen=cap)
        with filelock.FileLock(self.lock_path, timeout=10):
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    try:
                        int(event.get("prompt_tokens", 0) or 0)
                        int(event.get("completion_tokens", 0) or 0)
                        float(event.get("duration_ms", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if workspace_filter and event.get("workspace") != workspace_filter:
                        continue
                    if session_id and event.get("session_id") != session_id:
                        continue
                    if model_id and event.get("model_id") != model_id:
                        continue
                    events.append(event)
        return list(events)
