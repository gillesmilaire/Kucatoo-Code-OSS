"""
Skill Executor - Executes skills, resolving dependencies and composing results.

Supports four skill types:
  - TOOL:      Wraps a Phase 2 tool call with rendered parameters
  - AGENT:     Spawns a Phase 3 agent with skill's prompt + tool set
  - COMPOSITE: Chains sub-skills (sequential or parallel)
  - MEMORY:    Queries Phase 4 MemoryManager with rendered query template

Features:
  - Parameter validation (AC-6.20)
  - Timeout enforcement (AC-6.21)
  - Composition depth limit (AC-6.11)
  - Sequential and parallel composition (AC-6.7, AC-6.8)
  - Jinja2 template rendering with sandbox for safety (AC-6.17)
"""

from __future__ import annotations

import ast
import asyncio
import logging
import operator
import re
import time
from typing import Any, Optional

from model_harness.skills.dtos import (
    CompositionDepthExceededError,
    SkillDefinition,
    SkillError,
    SkillExecutionError,
    SkillResult,
    SkillNotFoundError,
    SkillType,
    SkillValidationError,
)

logger = logging.getLogger(__name__)

# Unicode private-use area markers to temporarily hide Jinja2 delimiters
# in user-supplied parameter values so they are not evaluated (AC-6.17).
_OPEN_MARKER = "\uE000"
_CLOSE_MARKER = "\uE001"


def _render_template(template_str: str, params: dict) -> str:
    """Render a Jinja2 template string safely.

    AC-6.17: User input is escaped - ``{{ 7*7 }}`` in parameter values
    is rendered literally, not evaluated as a Jinja2 expression.

    Uses Jinja2 SandboxedEnvironment if available; falls back to
    regex-based ``{{ var }}`` substitution that tolerates arbitrary
    whitespace around the variable name.
    """
    if not template_str:
        return ""

    # Pre-sanitise parameter values so any ``{{ }}`` / ``{% %}`` / ``{# #}``
    # in user-supplied data is rendered as literal text rather than being
    # evaluated by the template engine (AC-6.17). We hide the delimiters
    # behind Unicode private-use-area markers and restore them afterwards.
    def _hide(s: str) -> str:
        return (
            s.replace("{{", _OPEN_MARKER)
             .replace("}}", _CLOSE_MARKER)
             .replace("{%", "\uE002")
             .replace("%}", "\uE003")
             .replace("{#", "\uE004")
             .replace("#}", "\uE005")
        )

    def _restore(s: str) -> str:
        return (
            s.replace(_OPEN_MARKER, "{{")
             .replace(_CLOSE_MARKER, "}}")
             .replace("\uE002", "{%")
             .replace("\uE003", "%}")
             .replace("\uE004", "{#")
             .replace("\uE005", "#}")
        )

    safe_params = {
        key: (_hide(val) if isinstance(val, str) else val)
        for key, val in params.items()
    }

    try:
        from jinja2.sandbox import SandboxedEnvironment

        env = SandboxedEnvironment(autoescape=False)
        template = env.from_string(template_str)
        result = template.render(**safe_params)
        return _restore(result)

    except ImportError:
        # No Jinja2 available — substitute ``{{ name }}`` (any whitespace)
        # by hand. Statement/comment tags are left untouched, which is safe
        # because we never evaluate them; user values had their delimiters
        # hidden above so they cannot inject.
        result = template_str
        for key, val in safe_params.items():
            pattern = re.compile(
                r"\{\{\s*" + re.escape(key) + r"\s*\}\}"
            )
            result = pattern.sub(str(val), result)
        return _restore(result)


# Comparison operators the condition evaluator permits.
_CONDITION_CMPOPS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
}


def _eval_condition(expr: str, params: dict) -> bool:
    """Evaluate a CONDITIONAL composition gate without ``eval``/``exec``.

    Follows the same AST allow-list pattern as the workflow executor's
    ``_safe_eval``: literals, names (resolved against ``params``),
    boolean/unary operators, comparisons, and subscripting. Anything
    else (calls, attribute access, comprehensions, ...) is rejected.

    An empty condition is truthy (no gate). An unparseable or
    disallowed condition is treated as False (fail-closed) and logged.
    """
    expr = (expr or "").strip()
    if not expr:
        return True

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in params:
                return params[node.id]
            raise ValueError(f"name '{node.id}' not in params")
        if isinstance(node, ast.BoolOp):
            values = [_eval(v) for v in node.values]
            if isinstance(node.op, ast.And):
                result = True
                for v in values:
                    if not v:
                        return v
                    result = v
                return result
            if isinstance(node.op, ast.Or):
                for v in values:
                    if v:
                        return v
                return values[-1]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not _eval(node.operand)
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                cmp = _CONDITION_CMPOPS.get(type(op))
                if cmp is None:
                    raise ValueError("comparison op not permitted")
                right = _eval(comparator)
                if not cmp(left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.Subscript):
            return _eval(node.value)[_eval(node.slice)]
        raise ValueError(f"node type {type(node).__name__} not permitted")

    try:
        tree = ast.parse(expr, mode="eval")
        return bool(_eval(tree.body))
    except Exception as e:
        logger.warning(
            "Composition condition %r rejected (%s); treating as False",
            expr, e,
        )
        return False


class SkillExecutor:
    """Executes skills, resolving dependencies and composing results.

    Args:
        registry: SkillRegistry for skill lookup.
        harness: ModelHarness instance (for model queries in agent skills).
        tool_system: Phase 2 ToolSystem (for TOOL skills).
        agent_framework: Phase 3 AgentFramework (for AGENT skills).
        memory_manager: Phase 4 MemoryManager (for MEMORY skills).
        max_depth: Maximum composition depth (AC-6.11).
    """

    def __init__(
        self,
        registry: Any,
        harness: Any = None,
        tool_system: Any = None,
        agent_framework: Any = None,
        memory_manager: Any = None,
        max_depth: int = 5,
    ) -> None:
        self.registry = registry
        self.harness = harness
        self.tool_system = tool_system
        self.agent_framework = agent_framework
        self.memory = memory_manager
        self.max_depth = max_depth

    # ==================================================================
    # Public API
    # ==================================================================

    async def execute(
        self,
        skill_id: str,
        params: Optional[dict] = None,
        version: Optional[str] = None,
        context: Optional[dict] = None,
        depth: int = 0,
    ) -> SkillResult:
        """Execute a skill with the given parameters.

        AC-6.19: Returns SkillResult(success=True, output=...) on success.
        AC-6.20: Returns SkillResult(success=False, error=...) on validation failure.
        AC-6.21: Enforces timeout_sec.

        Args:
            skill_id: The skill to execute.
            params: Parameters for the skill.
            version: Specific version (optional).
            context: Additional context merged into params.
            depth: Current composition depth (internal, for recursion).

        Returns:
            SkillResult with output or error.
        """
        params = params or {}
        context = context or {}
        start = time.monotonic()

        # -- Resolve skill --
        skill = self.registry.get(skill_id, version)
        if not skill:
            raise SkillNotFoundError(skill_id)

        # -- Verify signature if signed (AC-6.18) --
        self.registry.verify_signature(skill)

        # -- Validate parameters (AC-6.20) --
        try:
            self._validate_params(skill, params)
        except SkillValidationError as e:
            return SkillResult(
                success=False,
                error=f"Missing required parameter: {e}",
                skill_id=skill.id,
                skill_type=skill.skill_type.value,
                duration_ms=0,
            )

        # -- Merge context --
        resolved_params = {**params, **context}

        # -- Check composition depth (AC-6.11) --
        if depth > self.max_depth:
            raise CompositionDepthExceededError(depth, self.max_depth)

        # -- Dispatch by skill type --
        try:
            if skill.skill_type == SkillType.TOOL:
                result = await self._execute_with_timeout(
                    self._execute_tool_skill(skill, resolved_params),
                    skill,
                )
            elif skill.skill_type == SkillType.AGENT:
                result = await self._execute_with_timeout(
                    self._execute_agent_skill(skill, resolved_params),
                    skill,
                )
            elif skill.skill_type == SkillType.COMPOSITE:
                result = await self._execute_composite_skill(
                    skill, resolved_params, depth
                )
            elif skill.skill_type == SkillType.MEMORY:
                result = await self._execute_with_timeout(
                    self._execute_memory_skill(skill, resolved_params),
                    skill,
                )
            else:
                raise SkillExecutionError(
                    skill.id, f"Unknown skill type: {skill.skill_type}"
                )

            result.skill_id = skill.id
            result.skill_type = skill.skill_type.value
            result.duration_ms = (time.monotonic() - start) * 1000
            return result

        except asyncio.TimeoutError:
            elapsed = (time.monotonic() - start) * 1000
            logger.warning("Skill '%s' timed out after %ss", skill.id, skill.timeout_sec)
            return SkillResult(
                success=False,
                error=f"Timeout after {skill.timeout_sec}s",
                skill_id=skill.id,
                skill_type=skill.skill_type.value,
                duration_ms=elapsed,
            )
        except SkillError:
            raise
        except Exception as e:
            elapsed = (time.monotonic() - start) * 1000
            logger.exception("Skill '%s' failed", skill.id)
            return SkillResult(
                success=False,
                error=str(e),
                skill_id=skill.id,
                skill_type=skill.skill_type.value,
                duration_ms=elapsed,
            )

    # ==================================================================
    # TOOL Skill Execution (AC-6.5)
    # ==================================================================

    async def _execute_tool_skill(
        self, skill: SkillDefinition, params: dict
    ) -> SkillResult:
        """Execute a TOOL skill: wrap a single Phase 2 tool call.

        AC-6.5: TOOL skill wraps Phase 2 tool -> calls tool correctly
        with rendered parameters.
        """
        if not self.tool_system:
            return SkillResult(
                success=False,
                error="Tool system not available",
                skill_id=skill.id,
            )

        # Resolve template args
        resolved_args = {}
        for key, template in skill.tool_args_template.items():
            if isinstance(template, str):
                resolved_args[key] = _render_template(template, params)
            else:
                resolved_args[key] = template

        # Also pass through any explicit params not covered by template
        for param in skill.parameters:
            if param.name in params and param.name not in resolved_args:
                resolved_args[param.name] = params[param.name]

        tool_result = await self.tool_system.execute_tool(
            skill.tool_name, **resolved_args
        )

        return SkillResult(
            success=getattr(tool_result, "success", True),
            output=getattr(tool_result, "output", str(tool_result)),
            skill_id=skill.id,
        )

    # ==================================================================
    # AGENT Skill Execution (AC-6.6)
    # ==================================================================

    async def _execute_agent_skill(
        self, skill: SkillDefinition, params: dict
    ) -> SkillResult:
        """Execute an AGENT skill: run a Phase 3 agent with the skill's prompt.

        AC-6.6: AGENT skill creates a Phase 3 agent with injected
        system prompt and tool set.
        """
        if not self.agent_framework:
            return SkillResult(
                success=False,
                error="Agent framework not available",
                skill_id=skill.id,
            )

        # Resolve system prompt template
        system_prompt = _render_template(
            skill.system_prompt_template, params
        )

        # Build the input prompt
        input_text = params.get("input", params.get("text", ""))
        if not input_text:
            # Build from parameters
            input_text = "\n".join(
                f"{p.name}: {params.get(p.name, p.default)}"
                for p in skill.parameters
            )

        # Format few-shot examples
        prompt = input_text
        if skill.examples:
            few_shot_parts = ["Here are examples of how this skill works:\n"]
            for ex in skill.examples[:3]:
                few_shot_parts.append(
                    f"Example:\nInput: {ex.get('input', '')}\nOutput: {ex.get('output', '')}\n"
                )
            few_shot_parts.append(f"\nNow process this input:\n{input_text}")
            prompt = "\n".join(few_shot_parts)

        # Create and run the agent
        agent = self.agent_framework.create_agent(
            agent_type=skill.agent_type,
            model_id=skill.model_preference,
            system_prompt=system_prompt,
            max_steps=skill.max_steps,
        )

        run_result = await self.agent_framework.run_agent(agent, prompt)

        output = getattr(run_result, "output", str(run_result))
        steps_count = len(getattr(run_result, "steps", []))

        return SkillResult(
            success=True,
            output=output,
            skill_id=skill.id,
            sub_results={"steps": steps_count},
        )

    # ==================================================================
    # COMPOSITE Skill Execution (AC-6.7, AC-6.8)
    # ==================================================================

    async def _execute_composite_skill(
        self,
        skill: SkillDefinition,
        params: dict,
        depth: int,
    ) -> SkillResult:
        """Execute a COMPOSITE skill: chain sub-skills.

        AC-6.7: Sequential composition - output of each sub-skill
        becomes input to the next.
        AC-6.8: Parallel composition - sub-skills run concurrently;
        total time is approximately max(sub_skill_times).
        """
        from model_harness.skills.dtos import CompositionLogic

        sub_results: dict[str, Any] = {}

        if skill.composition_logic == CompositionLogic.SEQUENTIAL:
            # -- Sequential: pass output forward --
            current_params = dict(params)
            last_output = None

            for sub_id in skill.sub_skills:
                result = await self.execute(
                    sub_id, current_params, depth=depth + 1
                )
                sub_results[sub_id] = result.to_dict()
                if result.success and result.output:
                    last_output = result.output
                    current_params["previous_output"] = result.output
                    current_params["input"] = result.output

            return SkillResult(
                success=True,
                output=last_output,
                skill_id=skill.id,
                sub_results=sub_results,
            )

        elif skill.composition_logic == CompositionLogic.PARALLEL:
            # -- Parallel: run all concurrently --
            tasks = [
                self.execute(sub_id, dict(params), depth=depth + 1)
                for sub_id in skill.sub_skills
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for i, sub_id in enumerate(skill.sub_skills):
                r = results[i]
                if isinstance(r, Exception):
                    sub_results[sub_id] = {"error": str(r)}
                else:
                    sub_results[sub_id] = r.to_dict()

            all_success = all(
                not isinstance(r, Exception) and r.success
                for r in results
            )

            return SkillResult(
                success=all_success,
                output=sub_results,
                skill_id=skill.id,
                sub_results=sub_results,
            )

        elif skill.composition_logic == CompositionLogic.CONDITIONAL:
            # -- Conditional: gate each sub-skill on the condition --
            # The condition is evaluated against the current params
            # before every sub-skill (so it can reference
            # ``previous_output``/``input`` to stop the chain). A
            # sub-skill whose gate is False is skipped; the composite
            # still succeeds with whatever output was produced.
            if not skill.condition:
                logger.warning(
                    "Skill '%s' uses CONDITIONAL composition without a "
                    "condition; running all sub-skills sequentially.",
                    skill.id,
                )
            current_params = dict(params)
            # Seed previous_output so conditions can reference it from
            # the very first sub-skill (unknown names fail closed).
            current_params.setdefault("previous_output", None)
            last_output = None
            for sub_id in skill.sub_skills:
                if not _eval_condition(skill.condition, current_params):
                    sub_results[sub_id] = {
                        "skipped": True,
                        "reason": "condition evaluated to False",
                    }
                    logger.debug(
                        "Skipping sub-skill '%s' of '%s': condition False",
                        sub_id, skill.id,
                    )
                    continue
                result = await self.execute(
                    sub_id, current_params, depth=depth + 1
                )
                sub_results[sub_id] = result.to_dict()
                if result.success and result.output:
                    last_output = result.output
                    current_params["previous_output"] = result.output
                    current_params["input"] = result.output
            return SkillResult(
                success=True,
                output=last_output,
                skill_id=skill.id,
                sub_results=sub_results,
            )

        else:
            # Unknown composition logic. Previously this branch
            # re-invoked _execute_composite_skill with identical
            # arguments, causing unbounded recursion (review finding H2).
            # Fail explicitly rather than spinning until RecursionError.
            logger.warning(
                "Skill '%s' uses unsupported composition logic '%s'; "
                "defaulting to sequential.",
                skill.id, skill.composition_logic,
            )
            # Fall through to sequential semantics so a misconfigured skill
            # still produces a result instead of recursing forever.
            current_params = dict(params)
            last_output = None
            for sub_id in skill.sub_skills:
                result = await self.execute(
                    sub_id, current_params, depth=depth + 1
                )
                sub_results[sub_id] = result.to_dict()
                if result.success and result.output:
                    last_output = result.output
                    current_params["previous_output"] = result.output
                    current_params["input"] = result.output
            return SkillResult(
                success=True,
                output=last_output,
                skill_id=skill.id,
                sub_results=sub_results,
            )

    # ==================================================================
    # MEMORY Skill Execution (AC-6.9)
    # ==================================================================

    async def _execute_memory_skill(
        self, skill: SkillDefinition, params: dict
    ) -> SkillResult:
        """Execute a MEMORY skill: recall patterns from Phase 4 memory.

        AC-6.9: Queries MemoryManager with rendered memory_query_template.
        """
        if not self.memory:
            return SkillResult(
                success=False,
                error="Memory system not available",
                skill_id=skill.id,
            )

        query = _render_template(skill.memory_query_template, params)

        items = await self.memory.recall(
            query=query,
            top_k=5,
        )

        # Handle different return types from MemoryManager.recall
        memories = []
        if isinstance(items, list):
            for m in items:
                if isinstance(m, dict):
                    memories.append({
                        "content": m.get("content", str(m)),
                        "importance": m.get("importance", 0.5),
                    })
                elif hasattr(m, "content"):
                    memories.append({
                        "content": m.content,
                        "importance": getattr(m, "importance", 0.5),
                    })
                else:
                    memories.append({"content": str(m)})

        return SkillResult(
            success=True,
            output={"memories": memories, "count": len(memories)},
            skill_id=skill.id,
            sub_results={"count": len(memories)},
        )

    # ==================================================================
    # Helpers
    # ==================================================================

    async def _execute_with_timeout(
        self,
        coro: Any,
        skill: SkillDefinition,
    ) -> SkillResult:
        """Execute a coroutine with the skill's timeout."""
        timeout = max(1, skill.timeout_sec)
        return await asyncio.wait_for(coro, timeout=timeout)

    def _validate_params(
        self, skill: SkillDefinition, params: dict
    ) -> None:
        """Validate required parameters are present (AC-6.20).

        Raises:
            SkillValidationError: If a required parameter is missing.
        """
        for param in skill.parameters:
            if param.required and param.name not in params:
                raise SkillValidationError(
                    skill.id,
                    f"Missing required parameter: {param.name}",
                )
