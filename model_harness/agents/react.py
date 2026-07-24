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
import re
import time
from typing import Any, AsyncIterator

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import (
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
- Do NOT claim to have done something you haven't verified with a tool
- If stuck after 3 attempts, explain what you know and what you're missing

COMPLETING MULTI-PART TASKS (IMPORTANT):
- Many goals have MORE THAN ONE deliverable (e.g. "build a website" means
  several files; "refactor the module" means several edits). Do NOT stop
  after producing only part of the requested output.
- Before each FINAL_ANSWER, mentally enumerate EVERY part of the original
  goal. Only emit FINAL_ANSWER once ALL parts are done and verified.
- If you have produced one of several required files/edits, that is progress,
  NOT completion — continue to the next part.
- It is better to use many steps and finish the whole task than to stop early
  with an incomplete result.

TASKS WITH SIDE EFFECTS (files, edits, search results) — CRITICAL:
- If the goal asks you to CREATE, WRITE, EDIT, or GENERATE a file, you MUST
  actually call the write_file (or relevant) tool with the full content. Do
  NOT just describe the file or print its contents in your answer and claim
  it is created — the file does not exist until the tool returns success.
- Never emit FINAL_ANSWER claiming a file was created unless you have, in
  this same run, called the write tool AND seen its success observation.
- After writing a file, VERIFY it (e.g. list_files or read_file) before
  declaring the task complete, and quote the tool's confirmation in your
  answer.
- If asked for a path, give the actual path you wrote to, confirmed by the
  tool — never invent or assume a path.

When the ENTIRE goal is complete, respond with:
FINAL_ANSWER: [your final response, summarizing everything you did]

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

    # ── File-action guard helpers ──────────────────────────────────
    # These back the FINAL_ANSWER guard in run(): they let us refuse a
    # premature "done" when the goal requires creating a file that hasn't
    # actually been written yet.

    # Keywords that signal the goal requires writing/creating a file.
    _FILE_GOAL_KEYWORDS = re.compile(
        r"\b(create|write|save|generate|store|export|output|build|make|"
        r"produce|write_file|create_file)\b.*\b"
        r"(file|files|directory|folder|website|site|app|script|"
        r"\.txt|\.md|\.py|\.json|\.html|\.css|\.js|\.csv|\.yaml|\.yml|\.xml)\b",
        re.IGNORECASE,
    )
    # Tool actions that produce a file as a side effect.
    _WRITE_TOOL_ACTIONS = {"write_file", "create_file", "append_file"}

    def _needs_file_action(self, goal: str) -> bool:
        """True if the goal appears to require creating/writing a file."""
        return bool(self._FILE_GOAL_KEYWORDS.search(goal or ""))

    def _has_successful_write(self) -> bool:
        """True if a write/create tool has succeeded in this run.

        Inspects the accumulated agent state for any step whose action was a
        write tool and which did not record an error (a failed write leaves
        an error on the step and the loop continues, so a later
        FINAL_ANSWER with a non-errored write step means it succeeded).
        """
        if not self.state or not self.state.steps:
            return False
        for s in self.state.steps:
            if getattr(s, "action", None) in self._WRITE_TOOL_ACTIONS:
                if not getattr(s, "error", None):
                    return True
        return False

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

        # Build conversation history (first user message carries any
        # attached images as OpenAI content parts)
        messages: list[dict] = [
            {"role": "user", "content": self._build_user_content(goal)},
        ]

        collected_steps: list[AgentStep] = []

        # Get available tools (mode-adjusted: PLAN adds `ask_user`)
        tools = self._get_available_tools()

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
                # Thinking models (Kimi/DeepSeek/MiniMax) return reasoning
                # content that must be replayed on the assistant history
                # messages or later turns degrade (some APIs 400).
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
                    await self._finalize_run_memory()
                    return

                # Parse tool calls
                parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

                # ═══ Check for FINAL_ANSWER ═══
                # Require FINAL_ANSWER: at a line start (the documented
                # format) so a long answer that merely contains the substring
                # mid-paragraph doesn't trigger a premature exit.
                if re.search(r"(?m)^\s*FINAL_ANSWER:", thought):
                    final = re.split(r"(?m)^\s*FINAL_ANSWER:", thought)[-1].strip()
                    # Clean up any trailing quotes or brackets
                    final = final.strip("`'\"")

                    # Guard against the model claiming a file-creation task
                    # is done without ever calling the write tool. This is a
                    # known honesty gap: the model sometimes prints the file
                    # contents in its answer and claims "file saved at: ..."
                    # without invoking write_file. If the goal asks to
                    # create/write/save a file and no write tool has
                    # succeeded yet, reject the FINAL_ANSWER and force the
                    # agent to actually perform the action. This does not
                    # affect pure Q&A goals (no file keywords) or goals
                    # where a write tool already succeeded.
                    if self._needs_file_action(goal) and not self._has_successful_write():
                        step.observation = (
                            "You claimed the task is done and a file was saved, "
                            "but you have NOT actually called write_file yet this "
                            "run. Printing the file's contents in your answer does "
                            "NOT create it. You MUST call the write_file tool with "
                            "the full content and the correct path before the task "
                            "is complete. Do not emit FINAL_ANSWER until write_file "
                            "has returned success."
                        )
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        assistant_msg = {
                            "role": "assistant",
                            "content": thought,
                        }
                        if reasoning_content:
                            assistant_msg["reasoning_content"] = reasoning_content
                        messages.append(assistant_msg)
                        messages.append({
                            "role": "user",
                            "content": step.observation,
                        })
                        continue

                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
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

                    assistant_msg = {
                        "role": "assistant",
                        "content": thought,
                    }
                    if reasoning_content:
                        assistant_msg["reasoning_content"] = reasoning_content
                    messages.append(assistant_msg)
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
                    assistant_msg = {
                        "role": "assistant",
                        "content": thought,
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

        await self._finalize_run_memory()
