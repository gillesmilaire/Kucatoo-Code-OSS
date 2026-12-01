"""
Model-facing skill invocation — the ``use_skill`` tool (§2.3 of the
2026-08-15 opportunities plan).

Before this, the skills subsystem had no model-facing path: skills ran
only via the web Skills tab (POST /api/skills/execute) or the SkillDAG
sidecar. ``use_skill`` exposes the committed catalog to the agent loop —
the model sees the catalog block (agents/prompt_sections.py
SkillsCatalogSection) and invokes a skill by id.

Design:

  - One generic tool, registered by ``register_skill_tool`` once the
    ToolSystem and SkillLibrary both exist (factory wiring — same
    late-binding pattern as the MCP bridge).
  - Execution dispatches through ``SkillLibrary.execute_skill`` with a
    trusted policy captured from ``current_parent_agent`` (or a standalone
    confirm=False ToolSystem policy), so per-skill timeouts, sandboxed Jinja2
    rendering, composite depth limits, parameter validation, and the admission
    gate (candidates are not executable) all apply without widening authority.
  - ``params`` is a JSON object — skill schemas are per-skill and
    cannot be expressed in one static tool schema; the catalog block tells
    the model each skill's parameters.
  - Not read_only: EXPLORE/PLAN modes reject it at the executor's mode
    gate (conservative — composite skills may write). Confirmation-gated
    inner tools enforce their own gates inside the skill executor; a
    TOOL skill wrapping write_file still needs confirm/auto-approve, same
    as calling write_file directly.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from model_harness.agents.prompt_sections import format_skill_catalog

logger = logging.getLogger(__name__)

SKILL_TOOL_NAME = "use_skill"

_SKILL_TOOL_DESCRIPTION = (
    "Run a registered skill by id. Skills are reusable, versioned "
    "capabilities (code review, summarization, analysis, agent pipelines). "
    "The system prompt's 'Available skills' block lists each skill's id, "
    "description, and parameters — pass those parameters here as a JSON "
    "object string. Prefer a matching skill over hand-rolling the same "
    "workflow with raw tools."
)


def _parse_params(raw: Any) -> dict:
    """Accept a JSON object string, a dict, or empty → parameter dict."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw))
    except ValueError as exc:
        raise ValueError(
            f"params must be a JSON object string (e.g. "
            f"'{{\"filepath\": \"app.py\"}}'): {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError(
            f"params must be a JSON object, got {type(parsed).__name__}"
        )
    return parsed


def _make_skill_handler(skill_library: Any):
    """Build the async use_skill handler closed over the SkillLibrary."""

    async def _use_skill(skill_id: str = "", params: Any = None) -> str:
        """Execute a skill via the SkillLibrary (see module docstring)."""
        if not skill_id or not str(skill_id).strip():
            raise ValueError("skill_id is required (see 'Available skills')")
        skill_params = _parse_params(params)
        from model_harness.skills.policy import SkillExecutionPolicy

        executor = getattr(skill_library, "executor", None)
        policy = SkillExecutionPolicy.current(
            getattr(executor, "tool_system", None)
        )
        result = await skill_library.execute_skill(
            str(skill_id).strip(), skill_params, policy=policy
        )
        if not result.success:
            from model_harness.tools.dtos import ToolExecutionError

            raise ToolExecutionError(
                SKILL_TOOL_NAME,
                f"skill '{skill_id}' failed: {result.error or 'unknown error'}",
            )
        output = result.output
        if isinstance(output, (dict, list)):
            output = json.dumps(output, ensure_ascii=False, default=str)
        return str(output) if output is not None else "(no output)"

    return _use_skill


def register_skill_tool(
    tool_system: Any,
    skill_library: Any,
    *,
    enabled: bool = True,
    tags: Optional[list[str]] = None,
) -> Optional[str]:
    """Register the ``use_skill`` tool against a ToolSystem.

    Args:
        tool_system: Phase 2 ToolSystem (or its registry via ``.registry``).
        skill_library: The SkillLibrary the tool dispatches through.
        enabled: Config gate (HarnessConfig.skills_agent_enabled).
        tags: Optional dedicated registry tags; generic behavior stays ``skills``.

    Returns:
        The registered tool name, or None when skipped (disabled or either
        dependency missing) — fail-open, never raises.
    """
    try:
        if not enabled or tool_system is None or skill_library is None:
            return None
        registry = getattr(tool_system, "registry", tool_system)

        handler = _make_skill_handler(skill_library)
        tool = registry.register(
            fn=handler,
            name=SKILL_TOOL_NAME,
            description=_SKILL_TOOL_DESCRIPTION,
            tags=tags or ["skills"],
            timeout_sec=180.0,  # generous outer bound; skills have their
            # own per-skill timeout_sec enforced by the executor.
        )
        # Replace the signature-derived schema: ``params`` is a JSON object
        # string, not a plain string argument (same custom-spec pattern as
        # the MCP bridge).
        from model_harness.tools.dtos import ToolSpec

        tool.spec = ToolSpec(
            name=SKILL_TOOL_NAME,
            description=_SKILL_TOOL_DESCRIPTION,
            parameters={
                "skill_id": {
                    "type": "string",
                    "description": "Skill id from the 'Available skills' "
                    "block (e.g. 'code_review').",
                },
                "params": {
                    "type": "object",
                    "description": "Skill parameters as a JSON object "
                    "(see each skill's 'params' in the Available skills "
                    "block), e.g. {\"filepath\": \"app.py\"}. Omit or pass "
                    "{} when the skill takes no parameters.",
                },
            },
            required=["skill_id"],
        )
        logger.info("Registered '%s' tool (skills are model-visible)",
                    SKILL_TOOL_NAME)
        return SKILL_TOOL_NAME
    except Exception as exc:
        logger.warning(
            "Failed to register '%s' (fail-open): %s", SKILL_TOOL_NAME, exc
        )
        return None


__all__ = [
    "SKILL_TOOL_NAME",
    "register_skill_tool",
    "format_skill_catalog",
]
