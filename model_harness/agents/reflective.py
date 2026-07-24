"""
Reflective Agent (Phase 3) — ReAct with self-reflection and self-correction.

Extends the ReAct pattern with a reflection phase after each tool execution:
  1. THINK → 2. ACT → 3. OBSERVE → 4. REFLECT → (repeat or adjust)

Key behaviors:
  - Post-action reflection: assesses success, failure, or partial progress
  - Self-correction: retries failed actions with different arguments (AC-3.11)
  - Invalid JSON detection: self-corrects by re-parsing (AC-3.13)
  - Max retries: bounds the number of correction attempts
  - Plan change: can request a change of approach when stuck
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import (
    AgentStatus,
    AgentStep,
)

logger = logging.getLogger(__name__)


REFLECTIVE_SYSTEM_PROMPT = """\
You are an autonomous agent that works through tasks step by step with \
self-reflection.

For each step, you will:
1. **THINK**: Analyze the situation and decide what to do next
2. **ACT**: Use one of the available tools to make progress
3. **OBSERVE**: See the result of your action
4. **REFLECT**: Assess whether the action succeeded and if you should continue

CRITICAL RULES:
- Always think before acting
- Use tools to gather information, not to guess
- If a tool fails, try a different approach with different arguments
- When the goal is complete, respond with: FINAL_ANSWER: [your final response]
- If stuck after multiple attempts, explain what you know and what you're missing

Available tools:
{tool_descriptions}
"""


REFLECTION_PROMPT = """\
You are an AI agent that has just completed a step. Analyze the result \
and decide what to do next.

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

    Usage:
        agent = ReflectiveAgent(
            harness, tool_system,
            model_id="deepseek-v4-pro",
            max_steps=10,
            max_retries=3,
        )
        async for step in agent.run("Debug this failing code"):
            print(f"Step {step.step_number}: {step.status.value}")
    """

    def _default_system_prompt(self) -> str:
        return REFLECTIVE_SYSTEM_PROMPT.format(
            tool_descriptions=self._get_tool_descriptions()
        )

    async def _reflect(
        self,
        goal: str,
        step_num: int,
        action: Optional[str],
        observation: str,
    ) -> dict:
        """Perform reflection on the last action result.

        Returns:
            Dict with assessment, reasoning, next_action, revised_approach.
        """
        reflection_msg = REFLECTION_PROMPT.format(
            goal=goal,
            step_number=step_num,
            action=action or "(none)",
            observation=observation[:500],  # Truncate to avoid token bloat
        )

        # --- BUGFIX: Initialize raw before try block to avoid
        #     UnboundLocalError when _think() itself raises an exception
        #     before the assignment `raw = think_result.get(...)`.
        #     Previously used `"raw" in dir()` which is unreliable and
        #     always False inside a function scope.
        raw = ""

        try:
            think_result = await self._think(
                messages=[{"role": "user", "content": reflection_msg}],
                tools=[],
            )
            raw = think_result.get("content", "")

            # Try to parse JSON — extract the outermost { ... } block
            text = raw.strip()
            if "{" in text and "}" in text:
                start = text.index("{")
                end = text.rindex("}") + 1
                text = text[start:end]

            reflection = json.loads(text)
            return reflection
        except (json.JSONDecodeError, ValueError) as e:
            logger.debug("Reflection JSON parse failed: %s", e)
            return {
                "assessment": "unknown",
                "reasoning": raw[:200] if raw else "Could not parse reflection",
                "next_action": "continue",
                "revised_approach": "",
            }
        except Exception as e:
            logger.debug("Reflection failed: %s", e)
            return {
                "assessment": "unknown",
                "reasoning": f"Reflection error: {e}",
                "next_action": "continue",
                "revised_approach": "",
            }

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the reflective ReAct loop for a given goal.

        Yields each AgentStep as it completes, including reflection
        annotations in the thought field.

        Args:
            goal: The task/goal for the agent to accomplish.
            **kwargs: Optional overrides:
                - model_id: Override model for this run
                - max_steps: Override max steps

        Yields:
            AgentStep objects with reflection metadata.
        """
        # Initialize state
        self._init_state(goal, agent_type="reflective")
        self.model_id = kwargs.get("model_id", self.model_id)
        override_max_steps = kwargs.get("max_steps", self.max_steps)

        messages: list[dict] = [
            {"role": "user", "content": self._build_user_content(goal)},
        ]

        collected_steps: list[AgentStep] = []
        retry_count = 0

        # Get available tools (mode-adjusted: PLAN adds `ask_user`)
        tools = self._get_available_tools()

        # Yield initial step
        step_0 = AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nStarting reflective execution...",
            status=AgentStatus.THINKING,
        )
        self.state.add_step(step_0)
        collected_steps.append(step_0)
        yield step_0

        # ── Main reflective loop ───────────────────────────────────────
        for step_num in range(1, override_max_steps + 1):
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # ═══ THINK ═══
                think_result = await self._think(messages, tools)
                thought = think_result.get("content", "")
                raw_tool_calls = think_result.get("tool_calls", [])
                token_usage = think_result.get("token_usage", {})
                # Replay reasoning content on assistant history messages so
                # thinking models stay coherent across tool-loop turns.
                reasoning_content = think_result.get("reasoning_content")

                step.thought = thought
                step.token_usage = token_usage
                # Phase D: surface a context-compaction notice on the step
                # (step log / SSE) when _think compacted the history.
                if think_result.get("compaction_notice"):
                    step.notices.append(think_result["compaction_notice"])
                # Episodic memory: surfaced once per run when recall
                # injected memories into the system context.
                if think_result.get("memory_notice"):
                    step.notices.append(think_result["memory_notice"])

                # Budget check (AC-3.17)
                if self._check_budget(token_usage):
                    step.status = AgentStatus.FAILED
                    step.error = (
                        f"Token budget exceeded: "
                        f"{self.state.total_tokens + token_usage.get('total_tokens', 0)}"
                    )
                    self.state.budget_exceeded = True
                    self.state.status = AgentStatus.FAILED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # AC-3.13: Handle invalid JSON tool calls
                parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

                # ═══ FINAL_ANSWER detection ═══
                if "FINAL_ANSWER:" in thought:
                    final = thought.split("FINAL_ANSWER:")[-1].strip()
                    final = final.strip("`'\"")
                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # ═══ No tool calls ═══
                if not parsed_tool_calls:
                    step.observation = (
                        "No tool called. Trying again with explicit instruction."
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step
                    messages.append({
                        "role": "user",
                        "content": (
                            "You didn't use any tools. "
                            "Please use the available tools to make progress."
                        ),
                    })
                    continue

                # ═══ ACT + OBSERVE (one action at a time for reflection) ═══
                tc = parsed_tool_calls[0]
                step.action = tc["name"]
                step.action_input = tc["arguments"]
                step.status = AgentStatus.ACTING
                # NOTE: we intentionally do not yield here. The step is
                # yielded once below, after reflection, with its final state.
                # Yielding twice (ACTING then REFLECTING) caused callers that
                # collect every yielded step to see the same step_number
                # twice, which broke AC-3.11 retry verification (the test
                # compares consecutive tool-bearing steps and expected them
                # to be distinct iterations).

                # Execute tool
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

                # ═══ REFLECT ═══
                step.status = AgentStatus.REFLECTING

                reflection = await self._reflect(
                    goal=goal,
                    step_num=step_num,
                    action=step.action,
                    observation=step.observation or "",
                )

                assessment = reflection.get("assessment", "unknown")
                reasoning = reflection.get("reasoning", "")
                next_action = reflection.get("next_action", "continue")
                revised = reflection.get("revised_approach", "")

                # Append reflection to thought
                step.thought += (
                    f"\n\n[Reflection: {assessment}]\n"
                    f"[Reasoning: {reasoning}]"
                )

                # Handle failure with retry (AC-3.11)
                if assessment == "failure":
                    retry_count += 1
                    if retry_count >= self.max_retries:
                        step.status = AgentStatus.FAILED
                        step.output = (
                            f"Failed after {retry_count} retries. "
                            f"Last error: {step.observation}"
                        )
                        step.thought += f"\n[Retry {retry_count}/{self.max_retries}]"
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        self.state.status = AgentStatus.FAILED
                        collected_steps.append(step)
                        yield step
                        await self._finalize_run_memory()
                        return

                    step.thought += f"\n[Retry {retry_count}/{self.max_retries}]"

                    # Reset loop detector on retry
                    self._loop_detector.reset()
                    
                    # Feed revised approach to model so the next _think()
                    # generates different arguments (AC-3.11 fix)
                    if revised:
                        messages.append({
                            "role": "user",
                            "content": f"Previous attempt failed. Revised approach: {revised}"
                        })

                # Handle change_plan
                if next_action == "change_plan":
                    step.thought += f"\n[Change of plan: {revised}]"
                    assistant_msg = {
                        "role": "assistant",
                        "content": step.thought,
                        "tool_calls": self._format_tool_calls_for_history(step),
                    }
                    if reasoning_content:
                        assistant_msg["reasoning_content"] = reasoning_content
                    messages.append(assistant_msg)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": f"call_{step_num}",
                        "content": step.observation or "",
                    })
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Change of plan: {revised}\n"
                            f"Continue working on: {goal}"
                        ),
                    })
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step
                    continue

                # Handle complete
                if next_action == "complete":
                    step.status = AgentStatus.COMPLETED
                    step.output = (
                        step.output or f"Goal achieved in {step_num} steps"
                    )
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # Normal continue: add to conversation history
                assistant_msg = {
                    "role": "assistant",
                    "content": step.thought,
                    "tool_calls": self._format_tool_calls_for_history(step),
                }
                if reasoning_content:
                    assistant_msg["reasoning_content"] = reasoning_content
                messages.append(assistant_msg)
                messages.append({
                    "role": "tool",
                    "tool_call_id": f"call_{step_num}",
                    "content": step.observation or "",
                })

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                collected_steps.append(step)
                yield step

                # Reset retry count on success
                if assessment == "success":
                    retry_count = 0

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.error = f"{type(e).__name__}: {e}"
                step.observation = f"Error: {e}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                self.state.status = AgentStatus.FAILED
                collected_steps.append(step)
                yield step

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

        # ── Max steps exhausted ─────────────────────────────────────────
        if not collected_steps or collected_steps[-1].status != AgentStatus.COMPLETED:
            final_step = AgentStep(
                step_number=override_max_steps + 1,
                thought=(
                    f"Reached maximum steps ({override_max_steps}) "
                    f"without completing goal: {goal}"
                ),
                status=AgentStatus.FAILED,
                output=(
                    f"Unable to complete the task within "
                    f"{override_max_steps} steps."
                ),
            )
            self.state.add_step(final_step)
            self.state.status = AgentStatus.FAILED
            collected_steps.append(final_step)
            yield final_step

        await self._finalize_run_memory()
