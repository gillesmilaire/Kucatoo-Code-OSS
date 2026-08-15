"""
Subagent seam + ``task`` tool (§3.2 of the 2026-08-15 opportunities
plan).

Before this, a running agent could not delegate: teams/orchestrator is a
fixed pipeline, AGENT-type skills spawn pre-authored prompts, but the
model had no way to say "run this scoped subgoal as a child agent".
``task`` exposes exactly that — one delegation spine behind a tool
(pattern: dsh's subagent provider seam).

Safety model (all enforced here, not by prompt):
  - **Depth 1**: a child cannot spawn grandchildren (nesting guard).
  - **Mode clamp**: the child's mode is never MORE permissive than the
    parent's (EXPLORE < PLAN < WRITE_TEST < WRITE_NO_TEST).
  - **Budget passdown**: when the parent has a token budget, the child's
    ceiling is the parent's REMAINING budget (a delegation can never
    spend more than the parent had left).
  - **Approval inheritance**: the child inherits auto_confirm_tools.

The parent context flows via a ContextVar set by
``BaseAgent._execute_tool_call`` — the ToolExecutor copies contextvars
into its thread pool, so the tool sees the calling agent even when
dispatched off-loop.
"""

from __future__ import annotations

import contextvars
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

TASK_TOOL_NAME = "task"

# Set by BaseAgent._execute_tool_call while a parent agent's tool call
# is in flight; the task tool reads it to find its parent.
current_parent_agent: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "kucatoo_current_parent_agent", default=None
)

# Mode permissiveness ranking (child mode = min(parent, requested)).
from model_harness.agents.modes import AgentMode

_MODE_RANK = {
    AgentMode.EXPLORE: 0,
    AgentMode.PLAN: 1,
    AgentMode.WRITE_TEST: 2,
    AgentMode.WRITE_NO_TEST: 3,
}

# Default child step budget: a delegation is scoped, not a second run.
DEFAULT_CHILD_MAX_STEPS = 10
MAX_CHILD_MAX_STEPS = 30

# The reflective-complete fallback the child emits when it finishes via
# the reflection path without setting step.output ("Goal achieved in N
# steps") — never useful to relay to the parent (observed live
# 2026-08-15: the parent answered "SUBAGENT SAID: Goal achieved in 1
# steps" instead of the child's actual answer).
import re as _re

_FALLBACK_OUTPUT_RE = _re.compile(r"^Goal achieved in \d+ steps?$")


def _resolve_child_output(run_result: Any) -> str:
    """The child's actual answer, never the empty-completion fallback.

    Order: run output (unless fallback) → last step with a real output →
    the child's final THINK content (where a reflective-complete child
    leaves its answer; the harness-appended reflection block is
    stripped) → whatever there was.
    """
    output = (getattr(run_result, "output", "") or "").strip()
    if output and not _FALLBACK_OUTPUT_RE.match(output):
        return output
    steps = list(getattr(run_result, "steps", []) or [])
    for s in reversed(steps):
        s_out = (getattr(s, "output", "") or "").strip()
        if s_out and not _FALLBACK_OUTPUT_RE.match(s_out):
            return s_out
    for s in reversed(steps):
        thought = (getattr(s, "thought", "") or "").strip()
        if thought:
            return _re.split(r"\n\n\[Reflection:", thought)[0].strip()
    return output


def clamp_mode(parent_mode: Any, requested: Any) -> Any:
    """The stricter of the parent's and the requested mode."""
    parent_rank = _MODE_RANK.get(parent_mode, 3)
    requested_mode = requested if requested in _MODE_RANK else AgentMode.WRITE_TEST
    return (
        requested_mode
        if _MODE_RANK[requested_mode] <= parent_rank
        else parent_mode
    )


class SubagentRunner:
    """One delegation: spawn a child agent under the parent's guards."""

    def __init__(self, agent_framework: Any):
        self.agent_framework = agent_framework

    async def run(
        self,
        parent: Any,
        goal: str,
        *,
        max_steps: int = DEFAULT_CHILD_MAX_STEPS,
        model_id: Optional[str] = None,
        agent_type: str = "react",
        mode: Any = None,
    ) -> dict:
        """Run ``goal`` as a child agent; returns a result dict.

        Raises ValueError on any guard violation (depth, empty goal,
        exhausted parent budget) — surfaced by the tool as a clear
        observation the model can act on.
        """
        goal = (goal or "").strip()
        if not goal:
            raise ValueError("task goal is required")
        depth = int(getattr(parent, "_subagent_depth", 0))
        if depth >= 1:
            raise ValueError(
                "subagent nesting is not allowed (this agent is already "
                "a child; depth is capped at 1)"
            )

        framework = self.agent_framework or getattr(
            getattr(parent, "harness", None), "agent_framework", None
        )
        if framework is None:
            raise ValueError("no agent framework available for subagents")

        # Budget passdown: the child's ceiling is the parent's remainder.
        child_budget = 0  # 0 = unlimited (parent unlimited too)
        parent_budget = getattr(parent, "max_token_budget", 0) or 0
        if parent_budget > 0:
            parent_used = (
                getattr(parent.state, "total_tokens", 0)
                if getattr(parent, "state", None)
                else 0
            )
            child_budget = max(0, parent_budget - parent_used)
            if child_budget <= 0:
                raise ValueError(
                    "parent token budget is exhausted; no budget left to "
                    "delegate"
                )

        child = framework.create_agent(
            agent_type=agent_type,
            model_id=model_id,
            max_steps=max(1, min(int(max_steps), MAX_CHILD_MAX_STEPS)),
            mode=clamp_mode(getattr(parent, "mode", None), mode),
            auto_confirm_tools=getattr(parent, "auto_confirm_tools", False),
            max_token_budget=child_budget,
            # Lean context (latency mitigation, 2026-08-15): a scoped
            # delegation doesn't need episodic memory, the skills
            # catalog, or domain RAG — each would add embed/LLM latency
            # and system-prompt tokens to every child call.
            memory_recall_enabled=False,
            skills_catalog_enabled=False,
            domain_context_enabled=False,
        )
        child._subagent_depth = depth + 1

        run_result = await framework.run_agent(child, goal)
        output = _resolve_child_output(run_result)
        status = getattr(
            getattr(run_result, "status", None), "value", "unknown"
        )
        steps = len(getattr(run_result, "steps", []) or [])
        tokens = getattr(run_result, "total_tokens", 0)
        return {
            "output": str(output).strip(),
            "status": status,
            "steps": steps,
            "tokens": tokens,
            "agent_type": agent_type,
        }


_TASK_TOOL_DESCRIPTION = (
    "Delegate a scoped subgoal to a fresh child agent and get its final "
    "answer. Use for self-contained chunks of work (audit all routes for "
    "X, summarize this directory, research a sub-question) so the child's "
    "context use does not consume yours. The child runs with your mode's "
    "permissions (or stricter), inherits your approval setting, and its "
    "token ceiling is drawn from your remaining budget. One level of "
    "nesting only — the child cannot delegate further."
)


def register_subagent_tool(
    tool_system: Any,
    agent_framework: Any,
    *,
    enabled: bool = True,
) -> Optional[str]:
    """Register the ``task`` tool (factory wiring, fail-open)."""
    try:
        if not enabled or tool_system is None or agent_framework is None:
            return None
        registry = getattr(tool_system, "registry", tool_system)
        runner = SubagentRunner(agent_framework)

        async def _task(goal: str = "", max_steps: int = DEFAULT_CHILD_MAX_STEPS,
                        agent_type: str = "react",
                        description: str = "") -> str:
            """Run a scoped subgoal as a child agent (see module docstring)."""
            parent = current_parent_agent.get()
            if parent is None:
                raise ValueError(
                    "task is only available inside a running agent "
                    "(no parent agent context)"
                )
            result = await runner.run(
                parent, goal,
                max_steps=max_steps,
                agent_type=agent_type or "react",
            )
            summary = (
                f"[subagent {result['agent_type']}: {result['steps']} steps, "
                f"{result['tokens']} tokens, status={result['status']}]\n"
                f"{result['output']}"
            )
            return summary

        tool = registry.register(
            fn=_task,
            name=TASK_TOOL_NAME,
            description=_TASK_TOOL_DESCRIPTION,
            tags=["agents"],
            timeout_sec=600.0,  # outer bound; child caps still apply
        )
        from model_harness.tools.dtos import ToolSpec

        tool.spec = ToolSpec(
            name=TASK_TOOL_NAME,
            description=_TASK_TOOL_DESCRIPTION,
            parameters={
                "goal": {
                    "type": "string",
                    "description": "The scoped, self-contained subgoal for "
                    "the child agent.",
                },
                "max_steps": {
                    "type": "integer",
                    "description": f"Child step budget (default "
                    f"{DEFAULT_CHILD_MAX_STEPS}, max {MAX_CHILD_MAX_STEPS}).",
                },
                "agent_type": {
                    "type": "string",
                    "description": "react | planner | reflective "
                    "(default react).",
                },
                "description": {
                    "type": "string",
                    "description": "One line on why this is delegated "
                    "(for the run log).",
                },
            },
            required=["goal"],
        )
        logger.info("Registered '%s' tool (subagent delegation)", TASK_TOOL_NAME)
        return TASK_TOOL_NAME
    except Exception as exc:
        logger.warning(
            "Failed to register '%s' (fail-open): %s", TASK_TOOL_NAME, exc
        )
        return None


__all__ = [
    "TASK_TOOL_NAME",
    "_resolve_child_output",
    "SubagentRunner",
    "clamp_mode",
    "current_parent_agent",
    "register_subagent_tool",
]
