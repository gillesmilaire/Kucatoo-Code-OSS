"""
ReAct Agent (Phase 3) — Standard Reasoning + Acting loop.

Implements the ReAct pattern:
  1. THINK: Analyze the situation, decide next action
  2. ACT: Use a tool to make progress
  3. OBSERVE: Process the tool result
  4. REPEAT until goal is achieved or max_steps reached

Key behaviors:
  - FINAL_ANSWER detection to terminate the loop (AC-3.1, AC-3.2)
  - No-tool-call handling: prompts model to use tools
  - Error recovery: failed steps feed back into the loop
  - Max steps enforcement (AC-3.4)
  - Loop detection (AC-3.12)
  - Token budget tracking (AC-3.17)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import (
    AgentRunResult,
    AgentState,
    AgentStatus,
    AgentStep,
)

logger = logging.getLogger(__name__)


REACT_SYSTEM_PROMPT = """\
You are an autonomous agent that works through tasks step by step.

For each step, you will:
1. **THINK**: Analyze the current situation and decide what to do next
2. **ACT**: Use one of the available tools to make progress
3. **OBSERVE**: See the result of your action
4. **REPEAT**: Continue until the goal is achieved

CRITICAL RULES:
- Always think before acting
- Use tools to gather information, not to guess
- If a tool fails, try a different approach
- When the goal is complete, respond with: FINAL_ANSWER: [your final response]
- Do NOT claim to have done something you haven't verified with a tool
- If stuck after 3 attempts, explain what you know and what you're missing

Available tools:
{tool_descriptions}
"""


class ReActAgent(BaseAgent):
    """Standard ReAct (Reasoning + Acting) agent.

    Usage:
        agent = ReActAgent(harness, tool_system, model_id="deepseek-v4-pro")
        async for step in agent.run("Find the weather in Paris"):
            print(f"Step {step.step_number}: {step.status.value}")

    Or collect all steps:
        steps = []
        async for step in agent.run(goal):
            steps.append(step)
    """

    def _default_system_prompt(self) -> str:
        return REACT_SYSTEM_PROMPT.format(
            tool_descriptions=self._get_tool_descriptions()
        )

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the ReAct loop for a given goal.

        Yields each AgentStep as it completes. The consumer can process
        steps incrementally (streaming) or collect them all.

        Args:
            goal: The task/goal for the agent to accomplish.
            **kwargs: Optional overrides:
                - model_id: Override model for this run
                - max_steps: Override max steps

        Yields:
            AgentStep objects representing each reasoning step.
        """
        # Initialize state
        self._init_state(goal, agent_type="react")
        self.model_id = kwargs.get("model_id", self.model_id)
        override_max_steps = kwargs.get("max_steps", self.max_steps)

        # Build conversation history
        messages: list[dict] = [
            {"role": "user", "content": goal},
        ]

        collected_steps: list[AgentStep] = []
        total_start = time.time()

        # Get available tools
        tools = []
        if self.tool_system:
            tools = self.tool_system.get_openai_tools()

        # Yield initial planning step
        step_0 = AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nStarting ReAct loop...",
            status=AgentStatus.THINKING,
        )
        self.state.add_step(step_0)
        collected_steps.append(step_0)
        yield step_0

        # ── Main ReAct loop ──────────────────────────────────────
        for step_num in range(1, override_max_steps + 1):
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # ═══ THINK ═══
                think_result = await self._think(messages, tools)
                thought = think_result.get("content", "")
                raw_tool_calls = think_result.get("tool_calls", [])
                token_usage = think_result.get("token_usage", {})

                step.thought = thought
                step.token_usage = token_usage

                # Check budget (AC-3.17)
                if self._check_budget(token_usage):
                    step.status = AgentStatus.FAILED
                    step.error = (
                        f"Token budget exceeded: {self.state.total_tokens + token_usage.get('total_tokens', 0)} "
                        f"> {self.max_token_budget}"
                    )
                    if self.state:
                        self.state.budget_exceeded = True
                        self.state.status = AgentStatus.FAILED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step
                    return

                # Parse tool calls
                parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

                # ═══ Check for FINAL_ANSWER ═══
                if "FINAL_ANSWER:" in thought:
                    final = thought.split("FINAL_ANSWER:")[-1].strip()
                    # Clean up any trailing quotes or brackets
                    final = final.strip("`'\"")
                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    collected_steps.append(step)
                    yield step
                    return

                # ═══ Check for no tool calls ═══
                if not parsed_tool_calls:
                    step.observation = (
                        "No tool was called. Remember to use available tools."
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step

                    messages.append({
                        "role": "assistant",
                        "content": thought,
                    })
                    messages.append({
                        "role": "user",
                        "content": (
                            "You didn't use any tools. "
                            "Please use the available tools to make progress."
                        ),
                    })
                    continue

                # ═══ ACT: Execute each tool call ═══
                step.status = AgentStatus.ACTING

                for tc in parsed_tool_calls:
                    step.action = tc["name"]
                    step.action_input = tc["arguments"]

                    # Loop detection (AC-3.12)
                    if self.enable_loop_detection:
                        if self._loop_detector.observe(
                            step.action, step.action_input
                        ):
                            step.observation = (
                                f"Loop detected: action '{step.action}' "
                                f"with same input repeated {self.loop_threshold} times. "
                                f"Trying alternative approach."
                            )
                            step.status = AgentStatus.OBSERVING
                            step.duration_ms = (time.time() - step_start) * 1000
                            self.state.add_step(step)
                            collected_steps.append(step)
                            yield step

                            # Reset loop detector and prompt for alternative
                            self._loop_detector.reset()
                            messages.append({
                                "role": "user",
                                "content": (
                                    f"You seem to be repeating the same action. "
                                    f"Try a different approach to achieve: {goal}"
                                ),
                            })
                            break
                        else:
                            # Normal execution flow continues below
                            pass

                    # Yield ACTING state
                    step.status = AgentStatus.ACTING
                    yield step

                    # ═══ OBSERVE: Execute the tool ═══
                    step.status = AgentStatus.OBSERVING

                    success, output, error = await self._execute_tool_call(
                        step.action, step.action_input
                    )

                    if success:
                        try:
                            step.observation = json.dumps(
                                output, ensure_ascii=False, default=str
                            )
                        except (TypeError, ValueError):
                            step.observation = str(output)
                    else:
                        step.observation = f"Error: {error}"
                        step.error = error

                    yield step

                    # Add to conversation history
                    messages.append({
                        "role": "assistant",
                        "content": thought,
                        "tool_calls": self._format_tool_calls_for_history(step),
                    })
                    messages.append({
                        "role": "tool",
                        "tool_call_id": f"call_{step_num}",
                        "content": step.observation or "",
                    })

                    # Only process first tool call per step
                    break

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                collected_steps.append(step)

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.error = f"{type(e).__name__}: {e}"
                step.observation = f"Error: {type(e).__name__}: {e}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                self.state.status = AgentStatus.FAILED
                collected_steps.append(step)
                yield step

                # Feed error back for retry (if within limits)
                if step_num < override_max_steps:
                    messages.append({
                        "role": "user",
                        "content": (
                            f"The previous step failed: {step.observation}\n"
                            f"Please try a different approach."
                        ),
                    })
                    continue
                break

        # ── Max steps exhausted ──────────────────────────────────
        if not collected_steps or collected_steps[-1].status != AgentStatus.COMPLETED:
            final_step = AgentStep(
                step_number=override_max_steps + 1,
                thought=(
                    f"Reached maximum steps ({override_max_steps}) "
                    f"without completing goal: {goal}"
                ),
                status=AgentStatus.FAILED,
                output=(
                    f"I was unable to complete the task within "
                    f"{override_max_steps} steps. "
                    f"Completed {len(collected_steps)} steps. "
                    f"Last status: "
                    f"{collected_steps[-1].status.value if collected_steps else 'none'}"
                ),
            )
            self.state.add_step(final_step)
            self.state.status = AgentStatus.FAILED
            collected_steps.append(final_step)
            yield final_step
