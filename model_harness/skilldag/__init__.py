"""
SkillDAG integration (optional sidecar).

Wires the query pipeline to an external SkillDAG server
(``http://localhost:8000`` by default):

  - READ: :func:`enrich_with_skilldag` injects relevant skills into the
    system prompt before LLM calls.
  - WRITE: :func:`schedule_mining` mines new skills from finished
    (query, response) exchanges, fire-and-forget.

Dormant unless ``SKILLDAG_ENABLED=true``; every path fails open so a
sidecar outage never breaks a query.
"""

from model_harness.skilldag.client import SkillDagClient
from model_harness.skilldag.config import SkillDagConfig
from model_harness.skilldag.integration import (
    enrich_with_skilldag,
    mine_skills_after_query,
    schedule_mining,
)

__all__ = [
    "SkillDagClient",
    "SkillDagConfig",
    "enrich_with_skilldag",
    "mine_skills_after_query",
    "schedule_mining",
]
