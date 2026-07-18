"""Registration of the ``validate_runtime`` tool.

The tool function itself is SYNC — the ToolExecutor already runs sync
tools on its ThreadPoolExecutor (see model_harness/tools/executor.py),
where no event loop is running, so ``asyncio.run`` is safe there. If a
loop is somehow running anyway, we fall back to a clear error string.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def register_validation_tools(
    registry: ToolRegistry,
    harness,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the runtime-validation tool into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    @registry.register(
        name="validate_runtime",
        description=(
            "Closed-loop runtime validation of a workspace app: build "
            "(pip install), boot in Docker, probe discovered routes, and "
            "optionally auto-fix failures with an LLM escalation chain. "
            "Requires a running docker daemon. Returns a summary with "
            "status, iterations, probe stats, and the incident log path."
        ),
        tags=["validation", "runtime", "ported"],
        timeout_sec=600.0,
        requires_confirmation=True,
        read_only=False,
    )
    def validate_runtime(
        path: str = ".",
        entry_point: str = "",
        health_path: str = "/",
        auto_fix: bool = True,
        image: str = "python:3.11-slim",
    ) -> str:
        """Build -> boot -> probe -> fix a workspace app in Docker."""
        from model_harness.validation import (
            ValidationConfig,
            run_validation_loop,
        )

        resolved = common.resolve_path(path, "validate_runtime")
        if not resolved.is_dir():
            return f"Error: '{path}' is not a directory in the workspace"

        config = ValidationConfig(
            workspace_root=str(resolved),
            entry_point=entry_point,
            health_path=health_path,
            auto_fix=auto_fix,
            image=image,
        )
        try:
            result = asyncio.run(run_validation_loop(config, harness=harness))
        except RuntimeError as exc:
            # asyncio.run() cannot be called from a running event loop.
            return f"Error: validation could not start: {exc}"

        lines = [
            f"status: {result.status} (passed={result.passed})",
            f"iterations: {result.iterations}",
            f"probes: {result.probes_passed}/{result.probes_total} passed",
        ]
        if result.port:
            lines.append(f"port: {result.port}")
        if result.app_url:
            lines.append(f"app_url: {result.app_url}")
        if result.entry_point:
            lines.append(f"entry_point: {result.entry_point}")
        if result.error_message:
            lines.append(f"error: {result.error_message}")
        lines.append(f"incident_log: {result.incident_log_path}")
        lines.append(f"summary: {result.summary}")
        return "\n".join(lines)
