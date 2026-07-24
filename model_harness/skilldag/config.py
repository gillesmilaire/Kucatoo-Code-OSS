"""
SkillDAG integration configuration.

All settings come from environment variables (loaded into the process by
the web layer's ``load_dotenv``). Everything defaults to dormant: the
integration is inert unless ``SKILLDAG_ENABLED=true``.

``load()`` never raises — malformed values fall back to defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

_TRUE_VALUES = ("1", "true", "yes", "on")
_DEFAULT_URL = "http://localhost:8000"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def _env_url(name: str, default: str) -> str:
    raw = (os.environ.get(name) or "").strip().rstrip("/")
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return default


def _env_graph(name: str, default: str) -> str:
    raw = (os.environ.get(name) or "").strip()
    if raw and all(c.isalnum() or c in "-_" for c in raw):
        return raw
    return default


def _env_timeout(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.environ.get(name, "")))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SkillDagConfig:
    """Immutable snapshot of the SkillDAG integration settings.

    Attributes:
        enabled: Master kill switch for the whole integration.
        base_url: Base URL of the SkillDAG sidecar server.
        read_graph: Graph searched by the enrichment (read) path.
        write_graph: Graph mined skills are written to.
        timeout: Per-call HTTP timeout in seconds (search/health).
        enrich_enabled: Gate for the prompt-enrichment read path.
        mine_enabled: Gate for the skill-mining write path.
    """

    enabled: bool = False
    base_url: str = _DEFAULT_URL
    read_graph: str = "default"
    write_graph: str = "default"
    timeout: float = 5.0
    enrich_enabled: bool = True
    mine_enabled: bool = True

    @classmethod
    def load(cls) -> "SkillDagConfig":
        """Build a config from ``SKILLDAG_*`` environment variables.

        Never raises; invalid values fall back to defaults.
        """
        return cls(
            enabled=_env_bool("SKILLDAG_ENABLED", False),
            base_url=_env_url("SKILLDAG_URL", _DEFAULT_URL),
            read_graph=_env_graph("SKILLDAG_READ_GRAPH", "default"),
            write_graph=_env_graph("SKILLDAG_WRITE_GRAPH", "default"),
            timeout=_env_timeout("SKILLDAG_TIMEOUT", 5.0),
            enrich_enabled=_env_bool("SKILLDAG_ENRICH_ENABLED", True),
            mine_enabled=_env_bool("SKILLDAG_MINE_ENABLED", True),
        )
