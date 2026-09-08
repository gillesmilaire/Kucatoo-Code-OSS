"""
Per-workspace dead-end log — failed/blocked runs are recorded so future
runs with similar goals don't repeat approaches that already failed.

Storage: ``<workspace>/.kucatoo_deadends.jsonl`` — one JSON record per
line, following the per-workspace precedent of ``.kucatoo_backups/``
(web/routes_files.py). Records look like::

    {"ts": <epoch float>,
     "goal_hash": "<sha1 of normalized goal, first 12 hex>",
     "goal_excerpt": "<goal, <=160 chars>",
     "approach": "<deterministic episode summary, <=300 chars>",
     "verdict": "<stop_reason/status>",
     "errors": "<top errors excerpt, <=300 chars>"}

Design rules:
  - ALL I/O is fail-open: nothing in this module raises into the agent
    loop; a broken/missing/unwritable log simply yields no recall.
  - Matching is keyword/token-overlap (the house style — embeddings are
    frequently degraded offline, so we never depend on them).
  - Growth is capped at MAX_RECORDS entries: when the file exceeds the
    cap it is rewritten with only the newest records kept. Rewriting the
    whole file is simple and bounded; at 200 small records it is cheap.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

LOG_FILENAME = ".kucatoo_deadends.jsonl"

# Cap on retained records; the file is rewritten (newest kept) when an
# append pushes it past this count.
MAX_RECORDS = 200

# Relevance threshold: a record is relevant when its goal excerpt shares
# enough content words with the new goal (see find_relevant_deadends).
MIN_SCORE = 0.34
MIN_SHARED_WORDS = 2

_GOAL_EXCERPT_MAX = 160
_APPROACH_MAX = 300
_ERRORS_MAX = 300

# Small English stopword list — enough to keep matching on content words.
_STOPWORDS = frozenset(
    "a an and are as at be but by for from has have how i in is it its "
    "me my of on or so that the this to was what when where which who "
    "why will with you your".split()
)

_WORD_RE = re.compile(r"[a-z0-9_]+")


def _log_path(workspace_root: Optional[Path] = None) -> Path:
    """Path of the dead-end log for the workspace."""
    if workspace_root is None:
        from model_harness.tools.ported import common as ported_common

        workspace_root = ported_common.get_workspace_root()
    return Path(workspace_root) / LOG_FILENAME


def _normalize_goal(goal: str) -> str:
    """Whitespace/case-normalized goal used for hashing."""
    return " ".join((goal or "").lower().split())


def _content_tokens(text: str) -> set[str]:
    """Lowercase word tokens minus stopwords (empty for empty input)."""
    return {
        t for t in _WORD_RE.findall((text or "").lower())
        if t not in _STOPWORDS
    }


def load_dead_ends(workspace_root: Optional[Path] = None) -> list[dict]:
    """Load all dead-end records (oldest first). Fail-open: [] on any error."""
    try:
        path = _log_path(workspace_root)
        if not path.is_file():
            return []
        records: list[dict] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue  # tolerate a torn/corrupt line
            if isinstance(rec, dict):
                records.append(rec)
        return records
    except Exception as e:
        logger.debug("Dead-end log load failed (non-fatal): %s", e)
        return []


def record_dead_end(
    goal: str,
    approach: str,
    verdict: str,
    errors: str = "",
    workspace_root: Optional[Path] = None,
) -> Optional[dict]:
    """Append a dead-end record for the workspace. Fail-open.

    Returns the record written, or None when the write was not possible
    (missing/unwritable workspace) — callers must treat None as "skipped".
    Also None when no workspace is explicitly established (scoped or
    pinned): never write state into the bare cwd fallback.
    Trims the log to MAX_RECORDS (newest kept) when it exceeds the cap.
    """
    record = {
        "ts": time.time(),
        "goal_hash": hashlib.sha1(_normalize_goal(goal).encode("utf-8")).hexdigest()[:12],
        "goal_excerpt": (goal or "")[:_GOAL_EXCERPT_MAX],
        "approach": (approach or "")[:_APPROACH_MAX],
        "verdict": str(verdict or "failed"),
        "errors": (errors or "")[:_ERRORS_MAX],
    }
    try:
        if workspace_root is None:
            from model_harness.tools.ported import common as ported_common

            workspace_root = ported_common.get_explicit_workspace_root()
            if workspace_root is None:
                return None
        path = _log_path(workspace_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        # Growth cap: rewrite the file with only the newest records when
        # it has grown past MAX_RECORDS. Simple and bounded.
        records = load_dead_ends(path.parent)
        if len(records) > MAX_RECORDS:
            kept = records[-MAX_RECORDS:]
            path.write_text(
                "".join(
                    json.dumps(r, ensure_ascii=False) + "\n" for r in kept
                ),
                encoding="utf-8",
            )
        return record
    except Exception as e:
        logger.warning("Dead-end record write failed (non-fatal): %s", e)
        return None


def find_relevant_deadends(
    goal: str,
    k: int = 3,
    workspace_root: Optional[Path] = None,
) -> list[dict]:
    """Return up to ``k`` dead-end records relevant to ``goal``.

    Scoring is token overlap between the goal and each record's
    ``goal_excerpt`` (lowercase word tokens, stopwords dropped):
    ``score = |intersection| / |query tokens|``. A record is relevant when
    score >= MIN_SCORE OR it shares >= MIN_SHARED_WORDS content words.
    Ties break newest-first. Fail-open: [] when nothing matches or the
    log is unreadable.
    """
    query_tokens = _content_tokens(goal)
    if not query_tokens:
        return []
    try:
        records = load_dead_ends(workspace_root)
    except Exception:
        return []
    scored: list[tuple[float, int, dict]] = []
    # Iterate newest-first so the stable sort keeps newer records ahead
    # of older ones on equal scores.
    for rec in reversed(records):
        rec_tokens = _content_tokens(str(rec.get("goal_excerpt", "")))
        if not rec_tokens:
            continue
        shared = query_tokens & rec_tokens
        score = len(shared) / len(query_tokens)
        if score >= MIN_SCORE or len(shared) >= MIN_SHARED_WORDS:
            scored.append((score, len(scored), rec))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [rec for _score, _order, rec in scored[:k]]


def format_deadend_block(entries: list[dict]) -> str:
    """Render the system-prompt block for the recalled dead ends."""
    lines = ["=== Known dead ends (do not retry these blindly) ==="]
    for rec in entries:
        approach = str(rec.get("approach", "")).replace("\n", " ").strip()
        excerpt = str(rec.get("goal_excerpt", "")).replace("\n", " ").strip()
        verdict = str(rec.get("verdict", "failed"))
        line = f"- [{verdict}] {approach}"
        if excerpt:
            line += f" (goal: {excerpt})"
        lines.append(line)
    return "\n".join(lines)
