"""
SkillDAG sidecar HTTP client.

Thin, synchronous, stdlib-only (``urllib.request``) client for the
SkillDAG server's REST API, following the same conventions as the Tavily
``web_search`` tool in :mod:`model_harness.tools.builtin`:

  - never raises — every failure is reported in the return envelope
  - when the integration is disabled, calls short-circuit without
    touching the network

Endpoints used (SkillDAG server ``/api/v1``):

  - ``GET  /api/v1/health``
  - ``GET  /api/v1/graphs/{graph}/search?q=&top_k=&depth=``
  - ``POST /api/v1/graphs/{graph}/mine-skills``
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from model_harness.skilldag.config import SkillDagConfig

logger = logging.getLogger(__name__)

# Mining invokes an LLM server-side, so it gets a much longer timeout
# than search/health calls.
_MINE_TIMEOUT = 60.0
_HEALTH_TIMEOUT = 2.0

_DISABLED_ERROR = "disabled: SKILLDAG_ENABLED is not true"


class SkillDagClient:
    """Fail-open HTTP client for the SkillDAG sidecar server.

    Args:
        config: Integration settings snapshot.
        opener: Transport override for tests —
            ``opener(request, timeout) -> raw response body str``.
            Defaults to a ``urllib.request.urlopen`` wrapper.
    """

    def __init__(
        self,
        config: Optional[SkillDagConfig] = None,
        *,
        opener: Optional[Callable[[urllib.request.Request, float], str]] = None,
    ) -> None:
        self._cfg = config or SkillDagConfig.load()
        self._opener = opener or self._urlopen

    @staticmethod
    def _urlopen(req: urllib.request.Request, timeout: float) -> str:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")

    # ──────────────────────────────────────────────────────────────
    # Transport
    # ──────────────────────────────────────────────────────────────

    def _http_call(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        body: Optional[dict] = None,
    ) -> dict:
        """Perform one HTTP call, normalizing every outcome.

        Returns:
            ``{"ok": bool, "status": int, "data": Any|None,
            "error": str|None}`` — never raises.
        """
        if not self._cfg.enabled:
            return {"ok": False, "status": 0, "data": None,
                    "error": _DISABLED_ERROR}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            raw = self._opener(req, timeout)
        except urllib.error.HTTPError as e:
            return {"ok": False, "status": e.code, "data": None,
                    "error": f"http {e.code}"}
        except Exception as e:  # URLError, timeout, anything transport-level
            return {"ok": False, "status": 0, "data": None, "error": str(e)}
        try:
            parsed: Any = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            parsed = {"raw": raw}
        return {"ok": True, "status": 200, "data": parsed, "error": None}

    def _graph_url(self, graph_id: str, suffix: str = "") -> str:
        return f"{self._cfg.base_url}/api/v1/graphs/{graph_id}{suffix}"

    # ──────────────────────────────────────────────────────────────
    # API
    # ──────────────────────────────────────────────────────────────

    def health(self) -> bool:
        """True when the sidecar answers ``/api/v1/health``."""
        result = self._http_call(
            "GET", f"{self._cfg.base_url}/api/v1/health",
            timeout=_HEALTH_TIMEOUT,
        )
        return bool(result["ok"])

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        depth: int = 2,
        graph_id: Optional[str] = None,
    ) -> dict:
        """Search a graph for skills relevant to ``query``.

        Returns the server's ``{"matches", "neighbors", "conflicts"}``
        dict, or ``{}`` on any failure. A blank query short-circuits to
        empty lists without network traffic.
        """
        if not (query or "").strip():
            return {"matches": [], "neighbors": [], "conflicts": []}
        gid = graph_id or self._cfg.read_graph
        params = urllib.parse.urlencode({
            "q": query,
            "top_k": max(1, int(top_k)),
            "depth": max(0, int(depth)),
        })
        result = self._http_call(
            "GET", self._graph_url(gid, f"/search?{params}"),
            timeout=self._cfg.timeout,
        )
        if not result["ok"]:
            logger.debug("SkillDAG search failed: %s", result["error"])
            return {}
        data = result["data"]
        return data if isinstance(data, dict) else {}

    def mine_skills(
        self,
        user_query: str,
        response: str = "",
        *,
        max_skills: int = 5,
        graph_id: Optional[str] = None,
    ) -> dict:
        """Ask the server to extract reusable skills from an exchange.

        Returns the server's ``{"new_skills", "existing_skills",
        "skipped", "total_extracted"}`` dict, or ``{}`` on any failure.
        """
        if not (user_query or "").strip():
            return {}
        gid = graph_id or self._cfg.write_graph
        result = self._http_call(
            "POST",
            self._graph_url(gid, "/mine-skills"),
            timeout=_MINE_TIMEOUT,
            body={
                "user_query": user_query,
                "response": response,
                "max_skills": max(1, int(max_skills)),
            },
        )
        if not result["ok"]:
            logger.debug("SkillDAG mine-skills failed: %s", result["error"])
            return {}
        data = result["data"]
        return data if isinstance(data, dict) else {}
