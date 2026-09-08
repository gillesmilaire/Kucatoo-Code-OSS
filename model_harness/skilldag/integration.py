"""
High-level SkillDAG integration helpers (read + write paths).

These are the functions the query pipeline hooks call:

  - :func:`enrich_with_skilldag` — READ: render a prompt-context block
    from skills matching the user's query.
  - :func:`mine_skills_after_query` — WRITE: ask the server to mine
    reusable skills from a finished (query, response) exchange.
  - :func:`schedule_mining` — fire-and-forget wrapper for the write
    path, safe to call from async or sync contexts.

Everything here is fail-open: any error is logged at debug/warning
level and swallowed, so a SkillDAG outage can never break a query.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Optional

from model_harness.skilldag.client import SkillDagClient
from model_harness.skilldag.config import SkillDagConfig

logger = logging.getLogger(__name__)

# Rendering caps — keep the injected block small relative to the prompt.
_SNIPPET_CAP = 200
_BLOCK_CAP = 4000

_default_client: Optional[SkillDagClient] = None


def _get_default_client() -> SkillDagClient:
    """Lazily build the module-level client from env config."""
    global _default_client
    if _default_client is None:
        _default_client = SkillDagClient(SkillDagConfig.load())
    return _default_client


def _entry_fields(entry: Any) -> tuple[str, str]:
    """Extract ``(skill_id, description)`` from a search-result entry.

    Handles both the flat shape (``{"skill_id", "description"}``) and
    the nested shape (``{"skill_id", "node": {"description"}}``).
    """
    if not isinstance(entry, dict):
        return "", ""
    skill_id = str(entry.get("skill_id") or "")
    node = entry.get("node")
    desc_source = node if isinstance(node, dict) else entry
    description = str(desc_source.get("description") or "")
    return skill_id, description[:_SNIPPET_CAP]


def enrich_with_skilldag(
    query: str,
    *,
    cfg: Optional[SkillDagConfig] = None,
    client: Optional[SkillDagClient] = None,
    top_k: int = 5,
    depth: int = 2,
) -> str:
    """Render a SkillDAG context block for the system prompt (READ path).

    Returns an empty string when the integration is disabled, the query
    is blank, the search fails, or nothing matches — callers can append
    the result unconditionally.
    """
    try:
        cfg = cfg or SkillDagConfig.load()
        if not (cfg.enabled and cfg.enrich_enabled):
            return ""
        if not (query or "").strip():
            return ""
        client = client or _get_default_client()
        results = client.search(query, top_k=top_k, depth=depth)
        if not results:
            return ""

        lines: list[str] = ["[SkillDAG context]"]
        for entry in results.get("matches") or []:
            skill_id, desc = _entry_fields(entry)
            if skill_id:
                lines.append(f"- {skill_id}: {desc}" if desc else f"- {skill_id}")
        neighbors = [
            sid for sid, _ in (_entry_fields(e)
                               for e in results.get("neighbors") or [])
            if sid
        ]
        if neighbors:
            lines.append(
                "Related skills via typed edges: " + ", ".join(neighbors[:10])
            )
        conflicts = [
            sid for sid, _ in (_entry_fields(e)
                               for e in results.get("conflicts") or [])
            if sid
        ]
        if conflicts:
            lines.append("Avoid combining: " + ", ".join(conflicts[:10]))
        lines.append("[End of SkillDAG context]")

        if len(lines) <= 2:  # header + footer only — nothing matched
            return ""
        return "\n".join(lines)[:_BLOCK_CAP]
    except Exception as e:
        logger.debug("SkillDAG enrichment failed: %s", e)
        return ""


def mine_skills_after_query(
    user_query: str,
    response_text: str,
    *,
    cfg: Optional[SkillDagConfig] = None,
    client: Optional[SkillDagClient] = None,
    max_skills: int = 5,
) -> bool:
    """Mine skills from a finished exchange (WRITE path). Never raises.

    Returns True when a mine request was dispatched successfully;
    False when gated off, inputs are blank, or the call failed.
    """
    try:
        cfg = cfg or SkillDagConfig.load()
        if not (cfg.enabled and cfg.mine_enabled):
            return False
        if not (user_query or "").strip() or not (response_text or "").strip():
            return False
        client = client or _get_default_client()
        result = client.mine_skills(
            user_query, response_text, max_skills=max_skills
        )
        if result:
            logger.debug(
                "SkillDAG mined %s skills (%s new)",
                result.get("total_extracted", "?"),
                len(result.get("new_skills") or []),
            )
            return True
        return False
    except Exception as e:
        logger.debug("SkillDAG mining failed: %s", e)
        return False


def schedule_mining(user_query: str, response_text: str) -> None:
    """Fire-and-forget skill mining. Never raises, never blocks.

    Uses ``asyncio.to_thread`` when a loop is running (the web query
    path), otherwise a daemon thread.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        task = loop.create_task(
            asyncio.to_thread(mine_skills_after_query, user_query, response_text)
        )
        # Keep a reference until done so the task isn't GC'd early.
        task.add_done_callback(lambda _t: None)
        return
    threading.Thread(
        target=mine_skills_after_query,
        args=(user_query, response_text),
        daemon=True,
        name="skilldag-mine",
    ).start()
