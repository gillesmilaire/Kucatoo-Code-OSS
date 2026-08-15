"""
ReAct Agent (Phase 3) — Standard Reasoning + Acting loop.

Implements the ReAct pattern:
  1. THINK: Analyze the situation, decide next action
  2. ACT: Use a tool to make progress
  3. OBSERVE: Process the tool result
  4. REPEAT until goal is achieved or max_steps reached

Key behaviors:
  - FINAL_ANSWER detection to terminate the loop (AC-3.1, AC-3.2)
  - No-tool-call responses terminate as the final answer
  - Exact repeat tool calls get a nudge instead of re-execution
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
- If requirements are ambiguous or you need a decision from the user
  (tech stack, hosting, scope, etc.), use the ask_user tool IMMEDIATELY
  instead of guessing or saying "I should ask the user" — actually call it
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
- In WRITE & TEST mode, after writing a file you MUST also run a verifier
  tool (run_tests, run_python_script, validate_python_syntax,
  validate_code_quality, or validate_runtime) before FINAL_ANSWER; if
  verification is genuinely impossible, respond with BLOCKED: and the
  reason instead of claiming completion.
- If asked for a path, give the actual path you wrote to, confirmed by the
  tool — never invent or assume a path.

When the ENTIRE goal is complete, respond with:
FINAL_ANSWER: [your final response, summarizing everything you did]

When completion CANNOT be verified — missing verification criteria,
unreachable evidence, or an underspecified objective — do NOT guess a
completion. Respond at a line start with:
BLOCKED: [why it cannot be verified, plus the evidence boundary: what WAS
verified and what was NOT]
BLOCKED is a legitimate outcome, not a failure — it is always better than
a confident-but-unverified completion.

For tasks with side effects (files, edits), close the final response with
a scope section:
Verified: [what the evidence covers]
Not verified: [what it does not cover]

The mission contract in your system context states this run's verification
criteria — your FINAL_ANSWER must respect them (and the Verified: /
Not verified: close-out must be honest about what they cover).

If during the run you had to ask the user a clarifying question or make a
significant guess, close the final answer with one line:
"Next time: <a tighter version of the original prompt the user could reuse>"

Available tools:
{tool_descriptions}
"""


class ReActAgent(BaseAgent):
    """Standard ReAct (Reasoning + Acting) agent — a loop-engine strategy.

    The driver lives in :mod:`model_harness.agents.loop`
    (``AgentLoopEngine``); this class supplies the ReAct strategy
    surface and its system prompt.

    Usage:
        agent = ReActAgent(harness, tool_system, model_id="deepseek-v4-pro")
        async for step in agent.run("Find the weather in Paris"):
            print(f"Step {step.step_number}: {step.status.value}")
    """

    # ── loop-engine strategy surface (§2.2 Phase 2) ─────────────────
    # BLOCKED is checked BEFORE FINAL_ANSWER (reflective checks it in
    # the no-tool branch instead) — intentional difference.
    loop_agent_type = "react"
    check_blocked_before_final = True
    yield_acting = True       # yield ACTING before execution
    yield_observing = True    # yield OBSERVING after execution
    record_failed_calls = True  # repeat-cache records failures too

    def loop_intro(self, goal: str) -> str:
        return f"Goal: {goal}\nStarting ReAct loop..."

    def think_postprocess(self, thought: str) -> str:
        return thought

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
                - prior_messages: Resume-after-cap seeding

        Yields:
            AgentStep objects representing each reasoning step.
        """
        from model_harness.agents.loop import AgentLoopEngine

        async for step in AgentLoopEngine(self).run(goal, **kwargs):
            yield step
