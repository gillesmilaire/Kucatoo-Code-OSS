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

        # Build conversation history. A fresh run starts with the goal as
        # the first user message; a RESUME (Continue after a cap-hit) is
        # seeded with the prior run's persisted message history instead,
        # so the agent keeps its context across the stop/resume boundary.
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

        # Repeat-call nudge bookkeeping: canonical key (tool name +
        # sorted-args JSON) -> truncated observation from the first
        # execution. An exact repeat (same tool, same arguments) is not
        # executed again; the agent gets a synthetic observation pointing
        # at the earlier result instead (see the ACT section below).
        executed_calls: dict[str, str] = {}

        # Step-budget awareness: inject a 50% scope checkpoint (runs
        # >=10 steps) and 70%/90% wrap-up nudges (runs >=15) so the
        # agent can reassess scope and prioritise remaining work.
        _budget_warned: set[int] = set()

        # Leaked-markup nudges: how many times we've asked the model to
        # re-issue a tool call that arrived as malformed text. Capped so
        # a persistently-malformed model still terminates.
        markup_nudges = 0
        _MAX_MARKUP_NUDGES = 2

        def _count_successful_writes() -> int:
            return sum(
                1 for s in collected_steps
                if getattr(s, "action", None) in self._WRITE_TOOL_ACTIONS
                and not getattr(s, "error", None)
            )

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
        # while-loop (not for/range) so the budget can grow mid-run:
        # when the steps run out, the user may grant an extension
        # (see _offer_continue) and the loop keeps going.
        step_num = 0
        run_start = time.time()
        _time_warned: set[float] = set()
        while True:
            # ═══ Wall-clock time cap (max_time_sec) ═══
            # Pre-cap warnings at 80%/90% (each once), then the cap itself
            # offers a Continue prompt before stopping — same UX as the
            # step and token caps.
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
                    # Extend the budget by the granted seconds and reset
                    # the warning thresholds so the new window warns too.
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
                # wrap-up warnings for runs >=15. Short runs don't
                # benefit and the extra messages perturb tests. The
                # FINAL STEP (99) notice is ephemeral: removed from the
                # history after this THINK call so it can't perturb
                # compaction accounting or later prompts.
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

                # Check budget (AC-3.17). Instead of a hard stop, offer the
                # user a Continue prompt (same affordance as the step/time
                # caps); only stop if declined.
                if self._check_budget(token_usage):
                    used = self.state.total_tokens + token_usage.get('total_tokens', 0)
                    grant = await self._offer_continue(
                        reason="max_tokens",
                        goal=goal,
                        progress=f"{used} / {self.max_token_budget} tokens",
                    )
                    if grant["continue"]:
                        # Raise the ceiling by the granted amount and carry on.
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
                        if self.state:
                            self.state.budget_exceeded = True
                            self.state.status = AgentStatus.FAILED
                            self.state.stop_reason = "max_tokens"
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(step)
                        collected_steps.append(step)
                        yield step
                        await self._finalize_run_memory()
                        return

                # Parse tool calls
                parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

                # ═══ Check for BLOCKED first: the agent declines to claim
                # completion (verification impossible, objective
                # underspecified) — a legitimate terminal state, NOT a
                # failure. The file-action guard does not apply: blocking
                # *because* a write can't be verified is the point.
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
                            "NOT create it. If you still need to gather content "
                            "(e.g. finish reading a document — read_pdf supports "
                            "start_page for later pages), call those tools FIRST. "
                            "You MUST then call the write_file tool with "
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
                    self.state.stop_reason = "completed"
                    collected_steps.append(step)
                    yield step
                    await self._finalize_run_memory()
                    return

                # ═══ No tool call this step → final answer ═══
                # Termination fix: a response with NO tool call is the
                # final answer, even without the FINAL_ANSWER: prefix —
                # models frequently answer plainly, and treating that as
                # "forgot to use tools" burned the whole step budget on
                # nudge loops. The prefix path above is unchanged. The
                # file-action guard still applies so a file-creation goal
                # can't be "answered" without a real write.
                if not parsed_tool_calls:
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
                            "run. Printing the file's contents in your answer does "
                            "NOT create it. If you still need to gather content "
                            "(e.g. finish reading a document — read_pdf supports "
                            "start_page for later pages), call those tools FIRST. "
                            "You MUST then call the write_file tool with "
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

                # ═══ ACT: Execute each tool call ═══
                step.status = AgentStatus.ACTING

                for tc in parsed_tool_calls:
                    step.action = tc["name"]
                    step.action_input = tc["arguments"]

                    # Repeat-call nudge: an EXACT duplicate (same tool,
                    # same arguments) of a call already executed this run
                    # is not executed again — re-running it returns the
                    # same observation and was observed to burn the whole
                    # step budget (e.g. re-reading the same file 3+
                    # times). Instead we hand the agent a synthetic
                    # observation with the earlier result and tell it to
                    # use it or answer. Calls with different arguments
                    # are unaffected.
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
                        break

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

                    # ═══ Pre-tool steering checkpoint ═══
                    # A steer queued during the (slow) think above would
                    # otherwise wait a full tool execution + next step
                    # before the model sees it. Drain here, right before
                    # the tool runs; if anything landed, give the model
                    # one quick reconsideration turn so it can cancel or
                    # redirect the about-to-run tool call in response.
                    if self._drain_pending_instructions(messages):
                        reconsider = await self._think(messages, tools)
                        reconsidered_calls = self._parse_tool_calls(
                            reconsider.get("tool_calls", [])
                        )
                        if reconsidered_calls:
                            new_call = reconsidered_calls[0]
                            step.action = new_call.get("action", step.action)
                            step.action_input = new_call.get("input", step.action_input)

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

                    # Record the call (success or failure) so an exact
                    # repeat gets the nudge instead of a re-execution.
                    executed_calls[call_key] = (step.observation or "")[:500]

                    # A successful file mutation stales cached read
                    # results for the affected path — drop them so a
                    # re-read returns the new content, not the old.
                    if success and step.action in self._MUTATING_TOOL_ACTIONS:
                        self._invalidate_read_cache(
                            executed_calls, step.action_input
                        )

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
                # At the cap: fall through — the top-of-loop check
                # offers the user a budget extension before failing.

        # ── Max steps / time cap exhausted ──────────────────────
        # Reached when the user declined a Continue prompt on the step or
        # time cap. stop_reason was already set on the path that broke out
        # of the loop; only synthesize the final FAILED step here.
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
                    f"Completed {len(collected_steps)} steps "
                    f"({elapsed_s:.0f}s). "
                    f"Last status: "
                    f"{collected_steps[-1].status.value if collected_steps else 'none'}. "
                    f"Use Continue to resume from here."
                ),
            )
            self.state.add_step(final_step)
            self.state.status = AgentStatus.FAILED
            collected_steps.append(final_step)
            yield final_step

        await self._finalize_run_memory()
