"""
Reflective Agent Implementation (Phase 3).

Extends ReAct with a self-reflection step after each action.
The agent assesses its progress, detects errors, and adjusts strategy.

Covers AC-3.11 through AC-3.13.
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


REFLECTIVE_SYSTEM_PROMPT = """\
You are a reflective autonomous agent. After each action, you will \
analyze whether it succeeded and adjust your strategy.

For each step:
1. **THINK**: Analyze the situation and decide what to do.
2. **ACT**: Use a tool to make progress.
3. **OBSERVE**: See the result.
4. **REFLECT**: Assess progress, detect errors, adjust approach.
5. **REPEAT** until the goal is complete.

When complete, respond with: FINAL_ANSWER: [your response]

Available tools:
{tool_descriptions}
"""


REFLECTION_PROMPT_TEMPLATE = """\
You are an AI agent that has just completed a step. \
Analyze the result and decide what to do next.

Previous goal: {goal}
Current step: {step_number}
Action taken: {action}
Result: {observation}

Reflect on:
1. Did the action succeed? If not, why?
2. Are we making progress toward the goal?
3. Should we continue with the current plan or change approach?
4. Is there a simpler or more direct path?

Output your analysis as JSON:
{{
    "assessment": "success|partial|failure",
    "reasoning": "explanation of assessment",
    "next_action": "continue|retry|change_plan|complete",
    "revised_approach": "description of what to do next, if changing plan"
}}
"""


class ReflectiveAgent(BaseAgent):
    """ReAct agent with self-reflection after each step.

    Adds:
      - Post-action reflection (AC-3.11)
      - Retry with different arguments on failure (AC-3.11)
      - Loop detection (AC-3.12)
      - JSON self-correction (AC-3.13)
      - Token budget tracking (AC-3.17)
    """

    def _default_system_prompt(self) -> str:
        return REFLECTIVE_SYSTEM_PROMPT

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute reflective agent loop.

        Yields each AgentStep including reflection results.
        """
        self.model_id = kwargs.get("model_id", self.model_id)
        self.state = self._begin_state(goal)

        # Format system prompt with available tools
        tool_descriptions = self._format_tool_descriptions()
        self.system_prompt = self._default_system_prompt().format(
            tool_descriptions=tool_descriptions
        )

        yield AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nStarting reflective execution...",
            status=AgentStatus.THINKING,
        )

        messages: list[dict] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": goal},
        ]

        tools_schema = self.tools.openai_tools()
        retry_count = 0

        for step_num in range(1, self.max_steps + 1):
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # Check token budget (AC-3.17)
                if self.budget.exceeded:
                    step.status = AgentStatus.FAILED
                    step.output = (
                        f"Token budget exceeded ({self.budget.total_tokens} tokens >= "
                        f"{self.budget.max_tokens}). Agent stopped."
                    )
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.budget_exceeded = True
                    yield step
                    self._finalize_state(False, step.output)
                    return

                # === THINK ===
                response: ModelResponse = await self._think(
                    messages, tools=tools_schema or None
                )

                step.thought = response.content
                step.token_usage = {
                    "prompt": response.prompt_tokens,
                    "completion": response.completion_tokens,
                    "total": response.total_tokens,
                }

                # Check for FINAL_ANSWER
                final = self._parse_final_answer(response.content)
                if final is not None:
                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.transition_to(AgentStatus.COMPLETED)
                    yield step
                    self._finalize_state(True, final)
                    return

                # No tool calls
                if not response.has_tool_calls:
                    if not tools_schema:
                        # AC-3.2: No tools available
                        step.output = (
                            f"FINAL_ANSWER: I don't have any tools available "
                            f"to complete this task: {goal}"
                        )
                        step.thought = f"No tools available for goal: {goal}"
                        step.status = AgentStatus.COMPLETED
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        self.state.transition_to(AgentStatus.COMPLETED)
                        yield step
                        self._finalize_state(True, step.output)
                        return

                    step.observation = (
                        "No tool called. Trying again with explicit instruction."
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    yield step
                    messages.append({
                        "role": "assistant",
                        "content": response.content,
                    })
                    messages.append({
                        "role": "user",
                        "content": (
                            "You didn't use any tools. "
                            "Please use the available tools to make progress. "
                            "When done, respond with FINAL_ANSWER: <answer>."
                        ),
                    })
                    continue

                # === ACT (one action at a time for reflection) ===
                tool_call = response.tool_calls[0]
                func = tool_call.get("function", {})
                step.action = func.get("name", "")
                try:
                    step.action_input = json.loads(func.get("arguments", "{}"))
                except (json.JSONDecodeError, TypeError):
                    # AC-3.13: Self-correct invalid JSON by defaulting
                    step.action_input = {}
                    step.thought += (
                        "\n[Note: Tool arguments were not valid JSON, "
                        "using empty args.]"
                    )

                # Confirmation gate (AC-3.18)
                if self._check_confirmation_needed(step.action, step.action_input):
                    step.status = AgentStatus.PAUSED
                    step.thought += f"\n[Confirmation required for: {step.action}]"
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    yield step
                    messages.append({
                        "role": "assistant",
                        "content": step.thought,
                    })
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Tool '{step.action}' requires confirmation. "
                            "Please confirm or try a different approach."
                        ),
                    })
                    continue

                step.status = AgentStatus.ACTING
                yield step

                # === OBSERVE ===
                tool = self.tools.get(step.action)
                if tool is None:
                    step.observation = f"Error: Unknown tool '{step.action}'"
                else:
                    result = await self.executor.execute(
                        tool, step.action_input or {}
                    )
                    step.observation = json.dumps(result.to_dict(), ensure_ascii=False)

                # === REFLECT ===
                reflection_msg = REFLECTION_PROMPT_TEMPLATE.format(
                    goal=goal,
                    step_number=step_num,
                    action=step.action or "(none)",
                    observation=step.observation or "(none)",
                )

                reflection_response: ModelResponse = await self._think(
                    [{"role": "user", "content": reflection_msg}],
                    tools=[],
                )

                # Track reflection cost
                self.budget.record(
                    reflection_response.prompt_tokens,
                    reflection_response.completion_tokens,
                )

                # Parse reflection (AC-3.13: handle invalid JSON gracefully)
                reflection: dict[str, Any] = {}
                try:
                    reflection = json.loads(reflection_response.content)
                    if not isinstance(reflection, dict):
                        reflection = {}
                except json.JSONDecodeError:
                    reflection = {
                        "assessment": "unknown",
                        "next_action": "continue",
                    }

                step.thought += (
                    f"\n\n[Reflection: {reflection.get('assessment', 'unknown')}]"
                )
                reasoning = reflection.get("reasoning", "")
                if reasoning:
                    step.thought += f"\n[Reasoning: {reasoning}]"

                # Handle failure with retry (AC-3.11)
                assessment = reflection.get("assessment", "unknown")
                if assessment == "failure":
                    retry_count += 1
                    if retry_count >= self.max_retries:
                        step.status = AgentStatus.FAILED
                        step.output = (
                            f"Failed after {retry_count} retries. "
                            f"Last error: {step.observation}"
                        )
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        self.state.transition_to(AgentStatus.FAILED)
                        yield step
                        self._finalize_state(False, step.output)
                        return
                    step.thought += (
                        f"\n[Retry {retry_count}/{self.max_retries}]"
                    )

                # Loop detection (AC-3.12)
                looped = self.loop_detector.observe(
                    step.action or "", step.action_input or {}
                )
                if looped:
                    step.thought += (
                        "\n[WARNING: Loop detected — same action+input "
                        "repeated 3 times. Forcing strategy change.]"
                    )
                    logger.warning(
                        "Reflective agent loop detected: action=%s",
                        step.action,
                    )
                    # Force a plan change
                    reflection["next_action"] = "change_plan"
                    reflection["revised_approach"] = (
                        "Avoid repeating the same action. Try a different tool "
                        "or approach."
                    )

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.status = AgentStatus.OBSERVING
                self.state.add_step(step)
                yield step

                # Add to conversation messages
                messages.append({
                    "role": "assistant",
                    "content": step.thought,
                    "tool_calls": self._format_tool_calls(step),
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": f"call_{step_num}",
                    "content": step.observation or "",
                })

                # Check reflection directives
                next_action = reflection.get("next_action", "continue")

                if next_action == "complete":
                    step.status = AgentStatus.COMPLETED
                    step.output = f"Goal achieved in {step_num} steps."
                    self.state.transition_to(AgentStatus.COMPLETED)
                    self._finalize_state(True, step.output)
                    return

                if next_action == "change_plan":
                    revised = reflection.get("revised_approach", "")
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Change of plan: {revised}"
                            if revised
                            else "Adjust strategy and continue."
                        ),
                    })

                # Write to memory if injected (AC-3.21)
                self._write_memory(
                    f"step_{step_num}_reflection",
                    {
                        "assessment": assessment,
                        "reasoning": reasoning,
                        "next_action": next_action,
                    },
                )

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.observation = f"Error: {type(e).__name__}: {e}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                yield step

                if step_num < self.max_steps:
                    messages.append({
                        "role": "user",
                        "content": (
                            f"The previous step failed: {step.observation}\n"
                            "Please try a different approach."
                        ),
                    })
                    continue
                break

        # Max steps exhausted
        final_step = AgentStep(
            step_number=self.max_steps + 1,
            thought=(
                f"Reached maximum steps ({self.max_steps}) without "
                f"completing goal: {goal}"
            ),
            status=AgentStatus.FAILED,
            output=(
                f"Unable to complete the task within {self.max_steps} steps. "
                f"Completed {len(self.state.steps)} steps."
            ),
        )
        self.state.add_step(final_step)
        self.state.transition_to(AgentStatus.FAILED)
        yield final_step
        self._finalize_state(False, final_step.output)
