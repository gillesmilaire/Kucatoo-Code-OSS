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
import re
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.modes import AgentMode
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
- If a choice is material and hard to reverse or infer (overwriting an
  existing deliverable, output location, scope), use the ask_user tool
  IMMEDIATELY instead of guessing or saying "I should ask the user" —
  actually call it. When a reasonable default exists, state it and proceed.
- When the goal is complete, respond with: FINAL_ANSWER: [your final response]
- If you asked a question or made a significant guess during the run, close
  with one line: "Next time: <a tighter version of the original prompt>"
- If completion CANNOT be verified (missing verification criteria,
  unreachable evidence, underspecified objective), do NOT guess a
  completion — choose "blocked" as the reflection's next_action and state
  the evidence boundary (what WAS and was NOT verified).
- For tasks with side effects (files, edits), close the final response
  with a scope section: "Verified: …" and "Not verified: …" — say plainly
  what the evidence does not cover.
- The mission contract in your system context states this run's
  verification criteria — FINAL_ANSWER must respect them.
- In WRITE & TEST mode, after writing files you must run a verifier tool
  (run_tests, run_python_script, validate_python_syntax,
  validate_code_quality, or validate_runtime) before FINAL_ANSWER; if
  verification is genuinely impossible, choose "blocked" with the reason
  instead of claiming completion.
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

Reflect briefly (under 120 words total):
1. Did the action succeed and produce NEW evidence?
2. What is the most direct next action? Avoid broad reconnaissance and
   repeat work unless new evidence justifies it.
3. If changing approach, name the concrete trigger and the new path.

Output your analysis as JSON:
{{
    "assessment": "success|partial|failure",
    "reasoning": "explanation of assessment",
    "next_action": "continue|retry|change_plan|complete|blocked",
    "revised_approach": "if changing plan: the new plan AND the trigger for abandoning the old one; if blocked: the evidence boundary — what WAS verified and what could NOT be, and why"
}}
"""

# Outcome semantics for next_action:
# - complete: goal achieved and verifiably done.
# - blocked: legitimate terminal state when completion cannot be verified
#   (missing verification criteria, unreachable evidence, underspecified
#   objective) — the agent declines to claim success rather than guess.
#   Prefer blocked over a confident-but-unverified completion.


_REFLECTION_BLOCK_RE = re.compile(
    r"\[Reflection:\s*\w+\]\s*\[Reasoning:[^\]]*\]", re.DOTALL
)


def _strip_model_reflections(text: str) -> str:
    """Remove ``[Reflection: ...]`` blocks the model generated itself.

    Reflections are the harness's job (via ``_reflect()``).  When the
    model echoes the pattern from conversation history it produces
    noise — sometimes 15+ identical blocks.  Strip them all; the
    harness appends the authoritative reflection afterwards.
    """
    return _REFLECTION_BLOCK_RE.sub("", text).rstrip()


def _dedup_lines(text: str, max_repeats: int = 2) -> str:
    """Collapse consecutive duplicate lines beyond *max_repeats*.

    Thinking models occasionally fall into a repetition loop and emit
    the same line 10-20 times.  This keeps at most *max_repeats*
    consecutive copies and drops the rest.
    """
    lines = text.split("\n")
    out: list[str] = []
    prev = None
    count = 0
    for line in lines:
        if line == prev:
            count += 1
            if count > max_repeats:
                continue
        else:
            prev = line
            count = 1
        out.append(line)
    return "\n".join(out)


class ReflectiveAgent(BaseAgent):
    """ReAct agent with self-reflection after each step - a loop-engine
    strategy (the driver lives in model_harness.agents.loop).

    Usage:
        agent = ReflectiveAgent(
            harness, tool_system,
            model_id="deepseek-flash",
            max_steps=10,
            max_retries=3,
        )
        async for step in agent.run("Debug this failing code"):
            print(f"Step {step.step_number}: {step.status.value}")
    """

    # -- loop-engine strategy surface (S2.2 Phase 2) --
    loop_agent_type = "reflective"
    # BLOCKED is checked inside the no-tool branch (react checks it
    # before FINAL_ANSWER) - intentional difference.
    check_blocked_before_final = False
    # Reflective yields each step ONCE, after reflection (yielding
    # ACTING+REFLECTING broke AC-3.11 retry verification - see the
    # note in the pre-engine loop). Intentional difference.
    yield_acting = False
    yield_observing = False
    # Failed calls are NOT repeat-cached: the AC-3.11 retry mechanism
    # legitimately re-executes the same tool with the same args after a
    # failure. Intentional difference.
    record_failed_calls = False
    # Legacy reflective error format (no type-name prefix).
    error_include_type_name = False

    def loop_intro(self, goal: str) -> str:
        return "Goal: " + goal + "\\nStarting reflective execution..."

    def think_postprocess(self, thought: str) -> str:
        # Strip model-generated [Reflection: ...] blocks and collapse
        # repetition loops. Reflections are the harness's job (via
        # _reflect); the model echoing the pattern from history
        # produces 15+ identical blocks.
        thought = _strip_model_reflections(thought)
        return _dedup_lines(thought)

    def _default_system_prompt(self) -> str:
        return REFLECTIVE_SYSTEM_PROMPT.format(
            tool_descriptions=self._get_tool_descriptions()
        )

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the reflective ReAct loop for a given goal.

        Yields each AgentStep as it completes, including reflection
        annotations in the thought field.

        Args:
            goal: The task/goal for the agent to accomplish.
            **kwargs: Optional overrides:
                - model_id: Override model for this run
                - max_steps: Override max steps
                - prior_messages: Resume-after-cap seeding

        Yields:
            AgentStep objects with reflection metadata.
        """
        from model_harness.agents.loop import AgentLoopEngine

        async for step in AgentLoopEngine(self).run(goal, **kwargs):
            yield step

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
            # Strip markdown code fences (```json ... ```) some models
            # wrap the reflection in.
            fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
            if fence:
                text = fence.group(1).strip()
            if "{" in text and "}" in text:
                start = text.index("{")
                end = text.rindex("}") + 1
                text = text[start:end]

            try:
                return json.loads(text)
            except (json.JSONDecodeError, ValueError):
                # Lenient fallback: pull the expected fields out of
                # near-JSON text (unquoted braces, trailing commas,
                # single quotes) instead of giving up entirely.
                fields = {}
                for key in (
                    "assessment", "reasoning", "next_action",
                    "revised_approach",
                ):
                    m = re.search(
                        rf'["\']?{key}["\']?\s*:\s*["\'](.*?)["\']\s*[,}}]',
                        text + "}",  # sentinel so a last field still matches
                        re.DOTALL,
                    )
                    if m:
                        fields[key] = m.group(1).strip()
                if fields.get("assessment"):
                    return {
                        "assessment": fields["assessment"],
                        "reasoning": fields.get("reasoning", ""),
                        "next_action": fields.get("next_action", "continue"),
                        "revised_approach": fields.get("revised_approach", ""),
                    }
                raise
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

    # -- REFLECT phase (ported verbatim from the pre-engine loop) --

    def _skip_model_reflection(self, step) -> bool:
        """Avoid a second provider call for successful writes-mode reads."""
        if self.mode not in (AgentMode.WRITE_TEST, AgentMode.WRITE_NO_TEST):
            return False
        return step.action in self._READ_TOOL_ACTIONS and not step.error

    @staticmethod
    def _append_truncation_continuation(run, observation: str) -> None:
        """Turn the existing range hint into an explicit next action."""
        match = re.search(
            r"read_file_lines\(start_line=\d+, end_line=\d+\)", observation
        )
        continuation = match.group(0) if match else (
            "grep_search and a bounded read_file_lines range"
        )
        run.messages.append({
            "role": "user",
            "content": (
                f"The previous read was truncated. Continue with {continuation}. "
                "Do not restart with another broad read; use the existing "
                "evidence and narrow to the implicated code."
            ),
        })

    async def post_observe(
        self, step, run, thought, reasoning_content, step_start, *,
        engine=None,
    ):
        """The reflection after each executed action.

        Returns for the engine driver:
          "terminal"          - run ends (driver yields + finalizes)
          "yielded_continue"  - step complete (driver yields + loops)
        Handles: failure-retry (AC-3.11), change_plan, blocked,
        complete, and the normal clean-thought history append.
        """
        step.status = AgentStatus.REFLECTING

        if self._skip_model_reflection(step):
            reflection = {
                "assessment": "success",
                "reasoning": (
                    "Read-only inspection recorded; no additional model "
                    "reflection is required before continuing."
                ),
                "next_action": "continue",
                "revised_approach": "",
            }
            if "(truncated" in (step.observation or ""):
                self._append_truncation_continuation(
                    run, step.observation or "")
        else:
            reflection = await self._reflect(
                goal=run.goal,
                step_num=step.step_number,
                action=step.action,
                observation=step.observation or "",
            )

        assessment = reflection.get("assessment", "unknown")
        reasoning = reflection.get("reasoning", "")
        next_action = reflection.get("next_action", "continue")
        revised = reflection.get("revised_approach", "")

        # Save the clean thought (without reflection) for conversation
        # history. Feeding reflections back into the history causes the
        # model to echo the pattern, producing 15+ identical
        # [Reflection: ...] blocks per step.
        clean_thought = step.thought

        # Append reflection to thought (for display / yield only)
        step.thought += (
            "\\n\\n[Reflection: {assessment}]\\n"
            "[Reasoning: {reasoning}]"
        ).format(assessment=assessment, reasoning=reasoning)

        # Handle failure with retry (AC-3.11). A different call is a new
        # approach, not another retry of the previous failed diagnostic.
        if assessment == "failure":
            retry_key = json.dumps(
                (step.action, step.action_input), sort_keys=True, default=str)
            if retry_key != run.retry_key:
                run.retry_count = 0
                run.retry_key = retry_key
            run.retry_count += 1
            if run.retry_count >= self.max_retries:
                step.status = AgentStatus.FAILED
                step.output = (
                    f"Failed after {run.retry_count} retries. "
                    f"Last error: {step.observation}"
                )
                step.thought += (
                    "\\n[Retry {r}/{m}]"
                ).format(r=run.retry_count, m=self.max_retries)
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(step)
                self.state.status = AgentStatus.FAILED
                run.collected_steps.append(step)
                return "terminal"

            step.thought += ("\\n[Retry {r}/{m}]").format(
                r=run.retry_count, m=self.max_retries
            )

            # Reset loop detector on retry
            self._loop_detector.reset()

            # Feed revised approach to model so the next _think()
            # generates different arguments (AC-3.11 fix)
            if revised:
                run.messages.append({
                    "role": "user",
                    "content": (
                        f"Previous attempt failed. "
                        f"Revised approach: {revised}"
                    ),
                })

        # Handle change_plan
        if next_action == "change_plan":
            step.thought += "\\n[Change of plan: {r}]".format(r=revised)
            assistant_msg = {
                "role": "assistant",
                "content": clean_thought + "\\n[Change of plan: " + revised + "]",
                "tool_calls": self._format_tool_calls_for_history(step),
            }
            if reasoning_content:
                assistant_msg["reasoning_content"] = reasoning_content
            if run.encrypted_content:
                assistant_msg["encrypted_content"] = run.encrypted_content
            run.messages.append(assistant_msg)
            run.messages.append({
                "role": "tool",
                "tool_call_id": (getattr(step, "tool_call_id", None)
                                  or f"call_{run.tool_call_offset + run.step_num}"),
                "content": step.observation or "",
            })
            run.messages.append({
                "role": "user",
                "content": (
                    f"Change of plan: {revised}\\n"
                    f"Continue working on: {run.goal}"
                ),
            })
            step.duration_ms = (time.time() - step_start) * 1000
            self.state.add_step(step)
            run.collected_steps.append(step)
            return "yielded_continue"

        # Handle blocked: the agent declines to claim completion
        # (verification impossible, objective underspecified) - a
        # legitimate terminal state, not a failure. stop_reason
        # "blocked" reaches the trace and the UI's done event.
        if next_action == "blocked":
            self._complete_terminal_step(
                step,
                revised or reasoning
                or f"Blocked after {run.step_num} steps",
                run.collected_steps, step_start,
                stop_reason="blocked",
            )
            return "terminal"

        # Normal continue: add to conversation history. Use
        # clean_thought (without reflection) to prevent the model from
        # echoing [Reflection: ...] blocks.
        assistant_msg = {
            "role": "assistant",
            "content": clean_thought,
            "tool_calls": self._format_tool_calls_for_history(step),
        }
        if reasoning_content:
            assistant_msg["reasoning_content"] = reasoning_content
        if run.encrypted_content:
            assistant_msg["encrypted_content"] = run.encrypted_content
        run.messages.append(assistant_msg)
        run.messages.append({
            "role": "tool",
            "tool_call_id": (getattr(step, "tool_call_id", None)
                                  or f"call_{run.tool_call_offset + run.step_num}"),
            "content": step.observation or "",
        })
        if next_action == "complete":
            # Reflection can request finalization, but it cannot terminate
            # the run after a tool call: only the main decode path may
            # complete, after the model produces an explicit FINAL_ANSWER.
            run.messages.append({
                "role": "user",
                "content": (
                    "Your reflection judged the goal complete. Respond now "
                    "with FINAL_ANSWER: followed by the final response. Do "
                    "not call another tool unless completion is not actually "
                    "supported by the evidence."
                ),
            })

        step.duration_ms = (time.time() - step_start) * 1000
        self.state.add_step(step)
        run.collected_steps.append(step)

        # Reset retry count on success
        if assessment == "success":
            run.retry_count = 0
            run.retry_key = ""

        return "yielded_continue"
