"""Structured incident log for the runtime validator.

JSONL-append to ``<workspace_root>/logs/validation_incidents.json``.
Uses the logging module (never print) and NEVER raises — a logging
failure must not crash the validator.
"""

from __future__ import annotations

import datetime
import json
import logging
import os

logger = logging.getLogger(__name__)

_LOG_FILENAME = "validation_incidents.json"


class IncidentLogger:
    """Append-only per-run incident log (JSONL + in-memory entries)."""

    def __init__(self, workspace_root: str):
        log_dir = os.path.join(workspace_root, "logs")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError as exc:
            logger.warning("IncidentLogger: cannot create %s: %s", log_dir, exc)
        self.log_path = os.path.join(log_dir, _LOG_FILENAME)
        self._entries: list[dict] = []

    # ── writing ──────────────────────────────────────────────────

    def _log(self, **fields) -> dict:
        entry = {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        entry.update(fields)
        self._entries.append(entry)
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:
            logger.warning("IncidentLogger: write failed: %s", exc)
        return entry

    def log_phase_failure(self, iteration: int, bundle) -> dict:
        return self._log(
            kind="phase_failure",
            iteration=iteration,
            phase=bundle.phase,
            error_type=bundle.error_type,
            error_message=bundle.message,
            stderr_tail=(bundle.stderr_tail or "")[-2000:],
            stdout_tail=(bundle.stdout_tail or "")[-2000:],
            traceback=(bundle.traceback or "")[-2000:],
            failed_probes=list(bundle.failed_probes or []),
        )

    def log_fix_attempt(
        self,
        iteration: int,
        model_id: str,
        outcome: str,
        escalated: bool,
    ) -> dict:
        return self._log(
            kind="fix_attempt",
            iteration=iteration,
            phase="fix",
            model_id=model_id,
            outcome=outcome,
            escalated=bool(escalated),
        )

    def log_terminal(self, status: str, summary: str) -> dict:
        return self._log(
            kind="terminal",
            iteration=-1,
            phase="terminal",
            outcome=status,
            error_message=summary,
        )

    def log_preflight(self, info: dict) -> dict:
        return self._log(
            kind="preflight",
            iteration=0,
            phase="preflight",
            **(info or {}),
        )

    # ── reading ──────────────────────────────────────────────────

    @property
    def entries(self) -> list[dict]:
        return list(self._entries)
