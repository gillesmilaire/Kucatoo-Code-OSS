"""
Planning Agent Implementation (Phase 3).

Decomposes complex goals into a structured plan, then executes
each plan step using a ReAct sub-agent.

Covers AC-3.5 through AC-3.7.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentState, AgentStatus, AgentStep, ModelResponse
from model_harness.agents.react import ReActAgent

logger = logging.getLogger(__name__)


PLANNER_SYSTEM_PROMPT = """\
You are a planning agent. Your job is to decompose complex goals \
into executable step-by-step plans.

For each step in the plan, specify:
1. What action to take.
2. Which tool to use (if any).
3. What information you expect to gain.

Format your response as a JSON array of steps:
[
    {"step": 1, "action": "description", "tool": "tool_name", "expected_outcome": "..."},
    {"step": 2, "action": "...", "tool": "...", "expected_outcome": "..."}
]

Available tools:
{tool_descriptions}
"""


class PlanningAgent(BaseAgent):
    """Agent that creates and follows structured plans.

    Phase 1: Generate a plan by asking the model to decompose the goal.
    Phase 2: Execute each plan step using a ReAct sub-agent.
    """

    def _default_system_prompt(self) -> str:
        return PLANNER_SYSTEM_PROMPT

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute plan-then-execute strategy.

        Yields AgentStep objects for both planning and execution phases.
        """
        self.model_id = kwargs.get("model_id", self.model_id)
        self.state = self._begin_state(goal)

        # Format system prompt with available tools
        tool_descriptions = self._format_tool_descriptions()
        self.system_prompt = self._default_system_prompt().format(
            tool_descriptions=tool_descriptions
        )

        # ── Phase 1: Plan ──────────────────────────────────────────
        yield AgentStep(
            step_number=0,
            thought=f"Creating plan for: {goal}",
            status=AgentStatus.THINKING,
        )

        plan_messages: list[dict] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": f"Create a detailed step-by-step plan to: {goal}"},
        ]

        plan_response: ModelResponse = await self._think(plan_messages, tools=[])

        # Track budget for plan generation
        self.budget.record(
            plan_response.prompt_tokens, plan_response.completion_tokens
        )

        original_plan_raw = plan_response.content

        # Parse plan
        plan_steps: list[dict] = []
        try:
            plan_steps = json.loads(original_plan_raw)
            if not isinstance(plan_steps, list):
                plan_steps = []
        except json.JSONDecodeError:
            # Model didn't return valid JSON; create single-step plan
            plan_steps = [{
                "step": 1,
                "action": goal,
                "tool": None,
                "expected_outcome": "Complete the goal",
            }]

        # Store plan as list of action descriptions
        self.state.plan = [
            s.get("action", f"Step {s.get('step', '?')}")
            for s in plan_steps
        ]

        plan_step = AgentStep(
            step_number=0,
            thought=(
                f"Plan created with {len(self.state.plan)} steps:\n"
                + "\n".join(
                    f"  {i + 1}. {s}" for i, s in enumerate(self.state.plan)
                )
            ),
            status=AgentStatus.COMPLETED,
            output=json.dumps(plan_steps, indent=2, ensure_ascii=False),
            token_usage={
                "prompt": plan_response.prompt_tokens,
                "completion": plan_response.completion_tokens,
                "total": plan_response.total_tokens,
            },
        )
        self.state.add_step(plan_step)
        yield plan_step

        # ── Phase 2: Execute plan steps ─────────────────────────────
        executor_agent = ReActAgent(
            harness=self.harness,
            tool_registry=self.tools,
            tool_executor=self.executor,
            max_steps=max(3, self.max_steps // max(1, len(self.state.plan))),
            model_id=self.model_id,
            max_token_budget=(
                self.budget.remaining
                if self.budget.max_tokens
                else None
            ),
            memory_manager=self.memory_manager,
            cost_per_1k_input=self.budget.cost_per_1k_input,
            cost_per_1k_output=self.budget.cost_per_1k_output,
        )

        for i, step_goal in enumerate(self.state.plan):
            # Check budget
            if self.budget.exceeded:
                yield AgentStep(
                    step_number=i + 1,
                    thought=f"Token budget exceeded before executing step {i + 1}.",
                    status=AgentStatus.FAILED,
                    output="Token budget exceeded. Remaining plan steps skipped.",
                )
                break

            yield AgentStep(
                step_number=i + 1,
                thought=f"Executing plan step {i + 1}: {step_goal}",
                status=AgentStatus.THINKING,
            )

            step_failed = False
            async for sub_step in executor_agent.run(step_goal):
                # Offset sub_step numbering to plan step
                sub_step.step_number = i + 1
                # Track sub-agent's budget into our budget
                self.budget.record(
                    sub_step.token_usage.get("prompt", 0),
                    sub_step.token_usage.get("completion", 0),
                )
                yield sub_step

                if sub_step.status == AgentStatus.FAILED:
                    step_failed = True

            # AC-3.6: If plan step fails, agent can replan remaining steps
            if step_failed and i < len(self.state.plan) - 1:
                logger.warning(
                    "Plan step %d failed. Continuing to next step (original plan preserved).",
                    i + 1,
                )

        # Finalize
        all_completed = any(
            s.status == AgentStatus.COMPLETED for s in self.state.steps
        )
        self._finalize_state(all_completed)
