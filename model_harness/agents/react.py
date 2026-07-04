"""
ReAct Agent Implementation (Phase 3).

Implements the standard ReAct (Reasoning + Acting) loop:
    THINK → ACT → OBSERVE → (repeat or complete)

Covers AC-3.1 through AC-3.4.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentState, AgentStatus, AgentStep, ModelResponse

logger = logging.getLogger(__name__)


REACT_SYSTEM_PROMPT = """\
You are an autonomous agent that works through tasks step by step.

For each step, you will:
1. **THINK**: Analyze the current situation and decide what to do next.
2. **ACT**: Use one of the available tools to make progress.
3. **OBSERVE**: See the result of your action.
4. **REPEAT**: Continue until the goal is achieved.

CRITICAL RULES:
- Always think before acting.
- Use tools to gather information, not to guess.
- If a tool fails, try a different approach.
- When the goal is complete, respond with: FINAL_ANSWER: [your final response]
- Do NOT claim to have done something you haven't verified with a tool.
- If stuck after 3 attempts, explain what you know and what you're missing.

Available tools:
{tool_descriptions}
"""


class ReActAgent(BaseAgent):
    """Standard ReAct agent.

    Executes the classic Reason-Act-Observe loop with:
      - Max-step enforcement (AC-3.4)
      - Loop detection (AC-3.12)
      - Token budget tracking (AC-3.17)
      - FINAL_ANSWER detection
      - Error recovery via retry messages
    """

    def _default_system_prompt(self) -> str:
        return REACT_SYSTEM_PROMPT

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the ReAct loop for a given goal.

        Yields each AgentStep as it completes (AC-3.14).
        """
        self.model_id = kwargs.get("model_id", self.model_id)
        self.state = self._begin_state(goal)

        # Format system prompt with available tools
        tool_descriptions = self._format_tool_descriptions()
        self.system_prompt = self._default_system_prompt().format(
            tool_descriptions=tool_descriptions
        )

        # Initial planning step
        yield AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nCreating plan...",
            status=AgentStatus.THINKING,
        )

        # Build conversation messages
        messages: list[dict] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": goal},
        ]

        tools_schema = self.tools.openai_tools()

        for step_num in range(1, self.max_steps + 1):
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # Check token budget before proceeding (AC-3.17)
                if self.budget.exceeded:
                    step.status = AgentStatus.FAILED
                    step.output = (
                        f"Token budget exceeded ({self.budget.total_tokens} tokens >= "
                        f"{self.budget.max_tokens}). Agent stopped to prevent cost overrun."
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

                # Check for FINAL_ANSWER (AC-3.1 completion path)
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

                # If no tool calls and no FINAL_ANSWER
                if not response.has_tool_calls:
                    # If no tools are available at all, the agent should
                    # produce a FINAL_ANSWER explaining it can't help (AC-3.2)
                    if not tools_schema:
                        step.output = (
                            f"FINAL_ANSWER: I don't have any tools available to "
                            f"complete this task: {goal}"
                        )
                        step.status = AgentStatus.COMPLETED
                        step.thought = (
                            f"No tools available. Cannot complete goal: {goal}"
                        )
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        self.state.transition_to(AgentStatus.COMPLETED)
                        yield step
                        self._finalize_state(True, step.output)
                        return

                    # Model didn't use tools — prompt it to try again
                    step.observation = (
                        "No tool was called. Remember to use available tools."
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

                # === ACT ===
                tool_call = response.tool_calls[0]
                func = tool_call.get("function", {})
                step.action = func.get("name", "")
                try:
                    step.action_input = json.loads(func.get("arguments", "{}"))
                except (json.JSONDecodeError, TypeError):
                    step.action_input = {}

                # Check for confirmation gate (AC-3.18)
                if self._check_confirmation_needed(step.action, step.action_input):
                    step.status = AgentStatus.PAUSED
                    step.thought += f"\n[Confirmation required for tool: {step.action}]"
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    yield step
                    # In a real system, we'd wait for external confirmation.
                    # For the loop, treat as a soft skip.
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
                # Execute the tool
                tool = self.tools.get(step.action)
                if tool is None:
                    step.observation = f"Error: Unknown tool '{step.action}'"
                else:
                    result = await self.executor.execute(
                        tool, step.action_input or {}
                    )
                    step.observation = json.dumps(result.to_dict(), ensure_ascii=False)

                step.status = AgentStatus.OBSERVING

                # Loop detection (AC-3.12)
                looped = self.loop_detector.observe(
                    step.action, step.action_input or {}
                )
                if looped:
                    step.thought += (
                        "\n\n[WARNING: Loop detected — same action+input "
                        "repeated 3 times. Trying alternative approach.]"
                    )
                    logger.warning(
                        "Agent loop detected: action=%s, args=%s",
                        step.action, step.action_input,
                    )

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                yield step

                # Add to messages for next iteration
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

                # Write to memory if injected (AC-3.21)
                self._write_memory(f"step_{step_num}_observation", step.observation)

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.observation = f"Error: {type(e).__name__}: {e}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                yield step

                # If still within limit, let agent retry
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

        # Exhausted max_steps without completion (AC-3.4)
        final_step = AgentStep(
            step_number=self.max_steps + 1,
            thought=(
                f"Reached maximum steps ({self.max_steps}) without "
                f"completing goal: {goal}"
            ),
            status=AgentStatus.FAILED,
            output=(
                f"I was unable to complete the task within "
                f"{self.max_steps} steps. "
                f"Completed {len(self.state.steps)} steps."
            ),
        )
        self.state.add_step(final_step)
        self.state.transition_to(AgentStatus.FAILED)
        yield final_step
        self._finalize_state(False, final_step.output)
