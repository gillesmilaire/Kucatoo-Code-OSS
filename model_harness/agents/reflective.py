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

Reflect on:
1. Did the action succeed? If not, why?
2. Are we making progress toward the goal?
3. Should we continue with the current plan or change approach? If you
   change it, say WHY: name the trigger (what failed, or what new
   information appeared) and state the new plan explicitly, so the run
   log shows why the original plan was abandoned.
4. Is there a simpler or more direct path?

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

        # Build conversation history. A fresh run starts with the goal as
        # the first user message; a RESUME (Continue after a cap-hit) is
        # seeded with the prior run's persisted message history instead.
        prior_messages = kwargs.get("prior_messages")
        if prior_messages:
            messages: list[dict] = [dict(m) for m in prior_messages]
            messages.append({
                "role": "user",
                "content": (
                    "[CONTINUING AFTER A CAP] The run was stopped at a cap. "
                    "Resume the task from where it left off; do not redo "
                    "already-completed work."
                ),
            })
        else:
            messages: list[dict] = [
                {"role": "user", "content": self._build_user_content(goal)},
            ]
        # Expose the live message history so the web layer can persist it
        # at run end (resume-after-stop: the Continue button re-creates an
        # agent seeded with this list instead of starting over).
        self._messages = messages

        collected_steps: list[AgentStep] = []
        retry_count = 0

        # Step-budget awareness: inject a 50% scope checkpoint (runs
        # >=10 steps) and 70%/90% wrap-up nudges (runs >=15) so the
        # agent can reassess scope and prioritise remaining work
        # instead of blindly continuing until the hard cut-off.
        _budget_warned: set[int] = set()

        def _count_successful_writes() -> int:
            return sum(
                1 for s in collected_steps
                if getattr(s, "action", None) in self._WRITE_TOOL_ACTIONS
                and not getattr(s, "error", None)
            )

        # Repeat-call nudge: canonical key -> truncated observation.
        # An exact duplicate call is not re-executed; the agent gets a
        # synthetic observation with the earlier result instead.
        executed_calls: dict[str, str] = {}

        # Leaked-markup nudges: how many times we've asked the model to
        # re-issue a tool call that arrived as malformed text. Capped so
        # a persistently-malformed model still terminates.
        markup_nudges = 0
        _MAX_MARKUP_NUDGES = 2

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
        # while-loop (not for/range) so the budget can grow mid-run:
        # when the steps run out, the user may grant an extension
        # (see _offer_continue) and the loop keeps going.
        step_num = 0
        run_start = time.time()
        _time_warned: set[float] = set()
        while True:
            # ═══ Wall-clock time cap (max_time_sec) ═══
            if self.max_time_sec > 0:
                pct = self._time_warning_pct(run_start)
                if pct is not None and pct not in _time_warned:
                    _time_warned.add(pct)
                    elapsed = time.time() - run_start
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[TIME BUDGET WARNING] {int(pct * 100)}% of the "
                            f"{self.max_time_sec:.0f}s time budget used "
                            f"({elapsed:.0f}s). Prioritize finishing the "
                            f"most important remaining work."
                        ),
                    })
                    self._pending_cap_warnings.append({
                        "kind": "max_time",
                        "pct": pct,
                        "elapsed": round(elapsed, 1),
                        "budget": self.max_time_sec,
                    })
                if self._check_time_budget(run_start):
                    if (collected_steps
                            and collected_steps[-1].status == AgentStatus.COMPLETED):
                        break
                    grant = await self._offer_continue(
                        reason="max_time",
                        goal=goal,
                        progress=f"{time.time() - run_start:.0f}s elapsed "
                                 f"(cap {self.max_time_sec:.0f}s)",
                    )
                    if not grant["continue"]:
                        if self.state:
                            self.state.stop_reason = "max_time"
                        break
                    run_start = time.time() - (
                        self.max_time_sec - grant["amount"]
                        if grant["amount"] < self.max_time_sec else 0
                    )
                    self.max_time_sec += grant["amount"]
                    _time_warned.clear()

            if step_num >= override_max_steps:
                # Budget exhausted. Completion and token-budget exits
                # `return` from inside the body and never reach here.
                if (collected_steps
                        and collected_steps[-1].status == AgentStatus.COMPLETED):
                    break
                extension = await self._offer_budget_extension(
                    goal, override_max_steps, len(collected_steps)
                )
                if extension <= 0:
                    break
                override_max_steps += extension
                # Re-arm wrap-up notices against the new budget.
                _budget_warned.clear()
                messages.append({
                    "role": "user",
                    "content": (
                        f"The user granted {extension} more steps "
                        f"({override_max_steps} total). Focus on completing "
                        f"the most important remaining work."
                    ),
                })
            step_num += 1
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # ═══ Step-budget awareness ═══
                # 50% scope checkpoint for runs >=10 steps; 70%/90%
                # wrap-up warnings for runs >=15. The FINAL STEP (99)
                # notice is ephemeral: removed after this THINK call.
                _ephemeral: list[dict] = []
                for pct, text in self._step_budget_notices(
                    step_num, override_max_steps, _count_successful_writes()
                ):
                    if pct not in _budget_warned:
                        _budget_warned.add(pct)
                        msg = {"role": "user", "content": text}
                        messages.append(msg)
                        if pct == 99:
                            _ephemeral.append(msg)

                # ═══ Mid-run user instructions ═══
                # Anything queued via POST /api/agent/instruct becomes a
                # user message the model sees on this THINK call.
                self._drain_pending_instructions(messages)

                # ═══ THINK ═══
                think_result = await self._think(messages, tools)
                for msg in _ephemeral:
                    try:
                        messages.remove(msg)
                    except ValueError:
                        pass
                thought = think_result.get("content", "")
                raw_tool_calls = think_result.get("tool_calls", [])
                token_usage = think_result.get("token_usage", {})
                # Replay reasoning content on assistant history messages so
                # thinking models stay coherent across tool-loop turns.
                reasoning_content = think_result.get("reasoning_content")

                # Strip model-generated [Reflection: ...] blocks and
                # collapse repetition loops.  Reflections are the
                # harness's job (via _reflect); the model echoing the
                # pattern from history produces 15+ identical blocks.
                thought = _strip_model_reflections(thought)
                thought = _dedup_lines(thought)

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

                # Budget check (AC-3.17). Offer Continue before stopping
                # (same affordance as the step/time caps).
                if self._check_budget(token_usage):
                    used = self.state.total_tokens + token_usage.get('total_tokens', 0)
                    grant = await self._offer_continue(
                        reason="max_tokens",
                        goal=goal,
                        progress=f"{used} / {self.max_token_budget} tokens",
                    )
                    if grant["continue"]:
                        self.max_token_budget += grant["amount"]
                        messages.append({
                            "role": "user",
                            "content": (
                                f"The user granted {grant['amount']:,} more "
                                f"tokens ({self.max_token_budget:,} total). "
                                f"Focus on completing the goal."
                            ),
                        })
                    else:
                        step.status = AgentStatus.FAILED
                        step.error = (
                            f"Token budget exceeded: {used} > "
                            f"{self.max_token_budget}"
                        )
                        self.state.budget_exceeded = True
                        self.state.status = AgentStatus.FAILED
                        self.state.stop_reason = "max_tokens"
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        await self._finalize_run_memory()
                        return

                # AC-3.13: Handle invalid JSON tool calls
                parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

                # ═══ FINAL_ANSWER detection ═══
                if re.search(r"(?m)^\s*FINAL_ANSWER:", thought):
                    final = re.split(r"(?m)^\s*FINAL_ANSWER:", thought)[-1].strip()
                    final = final.strip("`'\"")

                    # Guard: refuse premature "done" when the goal requires
                    # a file that hasn't been written yet.
                    if self._needs_file_action(goal) and not self._has_successful_write():
                        step.observation = (
                            "You claimed the task is done and a file was saved, "
                            "but you have NOT actually called write_file yet this "
                            "run. If you still need to gather content (e.g. "
                            "finish reading a document), call those tools FIRST. "
                            "You MUST then call the write_file tool with the full "
                            "content before the task is complete."
                        )
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        assistant_msg = {"role": "assistant", "content": thought}
                        if reasoning_content:
                            assistant_msg["reasoning_content"] = reasoning_content
                        messages.append(assistant_msg)
                        messages.append({"role": "user", "content": step.observation})
                        continue

                    # Verification guard (WRITE_TEST only): a run that
                    # actually wrote something must back the completion
                    # claim with verifier-class evidence (or go BLOCKED).
                    verification_nudge = self._verification_nudge()
                    if verification_nudge is not None:
                        step.observation = verification_nudge
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        assistant_msg = {"role": "assistant", "content": thought}
                        if reasoning_content:
                            assistant_msg["reasoning_content"] = reasoning_content
                        messages.append(assistant_msg)
                        messages.append({"role": "user", "content": step.observation})
                        continue

                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    self.state.stop_reason = "completed"
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # ═══ No tool calls → final answer ═══
                # Termination fix (ported from react.py): a response with
                # no tool call is the final answer.  The old nudge loop
                # ("You didn't use any tools") burned the whole step
                # budget.  The file-action guard still applies.
                if not parsed_tool_calls:
                    # BLOCKED terminal state (line-start "BLOCKED:"), same
                    # semantics as react.py: declining an unverifiable
                    # completion is legitimate, checked before the file
                    # guard and the genuine-final-answer path.
                    blocked = self._extract_blocked(thought)
                    if blocked is not None:
                        step.output = blocked
                        step.status = AgentStatus.COMPLETED
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        self.state.status = AgentStatus.COMPLETED
                        self.state.stop_reason = "blocked"
                        collected_steps.append(step)
                        yield step
                        await self._finalize_run_memory()
                        return

                    # Leaked-markup recovery: the model emitted a tool call
                    # as text (e.g. DeepSeek DSML) instead of a native
                    # tool_call. Nudge it to re-issue a proper call rather
                    # than terminating on garbage. Capped to avoid a loop.
                    if (
                        self._looks_like_leaked_markup(thought)
                        and markup_nudges < _MAX_MARKUP_NUDGES
                    ):
                        markup_nudges += 1
                        step.observation = (
                            "Your last response contained a tool call encoded "
                            "as plain text/markup, which could not be executed. "
                            "Re-issue the tool call using the proper tool-calling "
                            "format (do not write the call as text)."
                        )
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        messages.append({"role": "assistant", "content": thought})
                        messages.append({"role": "user", "content": step.observation})
                        continue

                    if self._needs_file_action(goal) and not self._has_successful_write():
                        step.observation = (
                            "You claimed the task is done and a file was saved, "
                            "but you have NOT actually called write_file yet this "
                            "run. If you still need to gather content (e.g. "
                            "finish reading a document), call those tools FIRST. "
                            "You MUST then call the write_file tool with the full "
                            "content before the task is complete."
                        )
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        assistant_msg = {"role": "assistant", "content": thought}
                        if reasoning_content:
                            assistant_msg["reasoning_content"] = reasoning_content
                        messages.append(assistant_msg)
                        messages.append({"role": "user", "content": step.observation})
                        continue

                    # Verification guard (WRITE_TEST only): a run that
                    # actually wrote something must back the completion
                    # claim with verifier-class evidence (or go BLOCKED).
                    verification_nudge = self._verification_nudge()
                    if verification_nudge is not None:
                        step.observation = verification_nudge
                        step.status = AgentStatus.OBSERVING
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        assistant_msg = {"role": "assistant", "content": thought}
                        if reasoning_content:
                            assistant_msg["reasoning_content"] = reasoning_content
                        messages.append(assistant_msg)
                        messages.append({"role": "user", "content": step.observation})
                        continue

                    # Genuine final answer — strip any residual leaked markup
                    # so the run output isn't raw DSML/XML.
                    step.output = self._strip_leaked_markup(thought)
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # ═══ ACT + OBSERVE (one action at a time for reflection) ═══
                tc = parsed_tool_calls[0]
                step.action = tc["name"]
                step.action_input = tc["arguments"]
                step.status = AgentStatus.ACTING

                # Repeat-call nudge: an EXACT duplicate (same tool, same
                # arguments) is not re-executed — hand back the earlier
                # result so the agent can move on instead of burning
                # budget re-reading the same file.
                call_key = step.action + "\x00" + json.dumps(
                    step.action_input or {}, sort_keys=True, default=str
                )
                if call_key in executed_calls:
                    step.observation = (
                        f"You already called '{step.action}' with these "
                        f"exact arguments earlier in this run; the result "
                        f"has not changed. Earlier result: "
                        f"{executed_calls[call_key]}\n"
                        f"Use that result to continue, or respond with "
                        f"your final answer now."
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    collected_steps.append(step)
                    yield step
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
                        "content": step.observation,
                    })
                    continue

                # NOTE: we intentionally do not yield here. The step is
                # yielded once below, after reflection, with its final state.
                # Yielding twice (ACTING then REFLECTING) caused callers that
                # collect every yielded step to see the same step_number
                # twice, which broke AC-3.11 retry verification (the test
                # compares consecutive tool-bearing steps and expected them
                # to be distinct iterations).

                # Pre-tool steering checkpoint: a steer queued during the
                # think would otherwise wait a full tool execution + next
                # step before the model sees it. Drain here, right before
                # the tool runs; if anything landed, give the model one
                # quick reconsideration turn so it can redirect the
                # about-to-run tool call.
                if self._drain_pending_instructions(messages):
                    reconsider = await self._think(messages, tools)
                    reconsidered_calls = self._parse_tool_calls(
                        reconsider.get("tool_calls", [])
                    )
                    if reconsidered_calls:
                        new_call = reconsidered_calls[0]
                        step.action = new_call.get("action", step.action)
                        step.action_input = new_call.get("input", step.action_input)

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

                # Record successful calls so an exact repeat gets the
                # nudge.  Failed calls are NOT recorded — the reflection
                # / retry mechanism (AC-3.11) legitimately re-executes
                # the same tool with the same args after a failure.
                if success:
                    executed_calls[call_key] = (step.observation or "")[:500]
                    # A successful file mutation stales cached read
                    # results for the affected path — drop them so a
                    # re-read returns the new content, not the old.
                    if step.action in self._MUTATING_TOOL_ACTIONS:
                        self._invalidate_read_cache(
                            executed_calls, step.action_input
                        )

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

                # Save the clean thought (without reflection) for conversation
                # history.  Feeding reflections back into the history
                # causes the model to echo the pattern, producing 15+
                # identical [Reflection: ...] blocks per step.
                clean_thought = step.thought

                # Append reflection to thought (for display / yield only)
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
                        "content": f"{clean_thought}\n[Change of plan: {revised}]",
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

                # Handle blocked: the agent declines to claim completion
                # (verification impossible, objective underspecified) — a
                # legitimate terminal state, not a failure. stop_reason
                # "blocked" reaches the trace and the UI's done event.
                if next_action == "blocked":
                    step.status = AgentStatus.COMPLETED
                    step.output = (
                        revised or reasoning
                        or f"Blocked after {step_num} steps"
                    )
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(step)
                    self.state.status = AgentStatus.COMPLETED
                    self.state.stop_reason = "blocked"
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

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
                # Use clean_thought (without reflection) to prevent the
                # model from echoing [Reflection: ...] blocks.
                assistant_msg = {
                    "role": "assistant",
                    "content": clean_thought,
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
                # At the cap: fall through — the top-of-loop check
                # offers the user a budget extension before failing.

        # ── Max steps / time cap exhausted ─────────────────────────────
        # Reached when the user declined a Continue prompt. stop_reason was
        # set on the breaking path; synthesize the final FAILED step here.
        if not collected_steps or collected_steps[-1].status != AgentStatus.COMPLETED:
            if self.state.stop_reason is None:
                self.state.stop_reason = "max_steps"
            reason_label = self.state.stop_reason.replace("_", " ")
            elapsed_s = time.time() - run_start
            final_step = AgentStep(
                step_number=override_max_steps + 1,
                thought=(
                    f"Reached the {reason_label} cap without completing "
                    f"goal: {goal}"
                ),
                status=AgentStatus.FAILED,
                output=(
                    f"Stopped at the {reason_label} cap. "
                    f"Completed {len(collected_steps)} steps ({elapsed_s:.0f}s). "
                    f"Use Continue to resume from here."
                ),
            )
            self.state.add_step(final_step)
            self.state.status = AgentStatus.FAILED
            collected_steps.append(final_step)
            yield final_step

        await self._finalize_run_memory()
