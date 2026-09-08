"""
Agent loop engine — ONE driver for all agent strategies (§2.2 Phase 2).

Both agent loops (react, reflective) ran the same driver skeleton with
strategy variations; every genuinely-shared block was already moved to
``BaseAgent`` in Phase 1/2 (seeding, guards/nudges, terminals, cap
gates). This module completes the consolidation: the driver lives here
once, and agent classes supply the strategy surface below.

Strategy surface (class attrs / methods on the agent):
  - ``loop_agent_type``: label for ``_init_state`` ("react"/"reflective")
  - ``loop_intro(goal)``: the step-0 thought text
  - ``check_blocked_before_final``: react checks BLOCKED before
    FINAL_ANSWER; reflective checks it inside the no-tool branch
    (intentional difference — preserved)
  - ``think_postprocess(thought)``: reflective strips/dedups
    model-echoed reflection blocks; react returns the thought as-is
  - ``yield_acting`` / ``yield_observing``: react yields ACTING before
    execution and OBSERVING after; reflective yields once, after its
    reflection (intentional — preserved)
  - ``record_failed_calls``: react records failed calls in the
    repeat-cache; reflective does not (its retry legitimately
    re-executes) (intentional — preserved)
  - ``post_observe(step, run)``: reflective's REFLECT phase
    (retry/change_plan/blocked/complete + its own history appends);
    react returns None and the driver appends history immediately

Verification: the golden behavior is the existing test suites — the
driver must produce byte-identical step streams per agent type.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional

from model_harness.agents.dtos import AgentStatus, AgentStep

logger = logging.getLogger(__name__)

_FINAL_ANSWER_RE = re.compile(r"(?m)^\s*FINAL_ANSWER:")
_MAX_MARKUP_NUDGES = 2


@dataclass
class RunState:
    """Per-run mutable state the driver and strategies share."""

    goal: str = ""
    messages: list[dict] = field(default_factory=list)
    collected_steps: list[AgentStep] = field(default_factory=list)
    executed_calls: dict[str, str] = field(default_factory=dict)
    budget_warned: set = field(default_factory=set)
    time_warned: set = field(default_factory=set)
    markup_nudges: int = 0
    override_max_steps: int = 0
    run_start: float = 0.0
    step_num: int = 0
    retry_count: int = 0  # reflective's AC-3.11 retry budget

    def count_successful_writes(self, write_actions) -> int:
        return sum(
            1 for s in self.collected_steps
            if getattr(s, "action", None) in write_actions
            and not getattr(s, "error", None)
        )


class AgentLoopEngine:
    """The single agent-loop driver. ``agent`` supplies the strategy."""

    def __init__(self, agent: Any):
        self.a = agent

    # ── strategy surface (read off the agent) ──────────────────────

    @property
    def check_blocked_before_final(self) -> bool:
        return getattr(self.a, "check_blocked_before_final", True)

    @property
    def yield_acting(self) -> bool:
        return getattr(self.a, "yield_acting", True)

    @property
    def yield_observing(self) -> bool:
        return getattr(self.a, "yield_observing", True)

    @property
    def record_failed_calls(self) -> bool:
        return getattr(self.a, "record_failed_calls", True)

    # ── the driver ─────────────────────────────────────────────────

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        a = self.a
        a._init_state(goal, agent_type=a.loop_agent_type)
        a.model_id = kwargs.get("model_id", a.model_id)

        run = RunState(
            goal=goal,
            override_max_steps=kwargs.get("max_steps", a.max_steps),
            run_start=time.time(),
        )
        run.messages = a._seed_run_messages(goal, kwargs.get("prior_messages"))
        tools = a._get_available_tools()

        step_0 = AgentStep(
            step_number=0,
            thought=a.loop_intro(goal),
            status=AgentStatus.THINKING,
        )
        a.state.add_step(step_0)
        run.collected_steps.append(step_0)
        yield step_0

        while True:
            cap_break, run.run_start = await a._run_time_cap_gate(
                goal=goal, messages=run.messages,
                collected_steps=run.collected_steps,
                run_start=run.run_start, time_warned=run.time_warned,
            )
            if cap_break:
                break

            if run.step_num >= run.override_max_steps:
                cap_break, run.override_max_steps = (
                    await a._run_step_cap_gate(
                        goal=goal, messages=run.messages,
                        collected_steps=run.collected_steps,
                        override_max_steps=run.override_max_steps,
                        budget_warned=run.budget_warned,
                    )
                )
                if cap_break:
                    break
            run.step_num += 1
            step_start = time.time()
            step = AgentStep(
                step_number=run.step_num, status=AgentStatus.THINKING
            )

            try:
                # ── budget notices (99 = ephemeral) + steering ──
                ephemeral: list[dict] = []
                for pct, text in a._step_budget_notices(
                    run.step_num, run.override_max_steps,
                    run.count_successful_writes(a._WRITE_TOOL_ACTIONS),
                ):
                    if pct not in run.budget_warned:
                        run.budget_warned.add(pct)
                        msg = {"role": "user", "content": text}
                        run.messages.append(msg)
                        if pct == 99:
                            ephemeral.append(msg)

                a._drain_pending_instructions(run.messages)

                # ── THINK ──
                think_result = await a._think(run.messages, tools)
                for msg in ephemeral:
                    try:
                        run.messages.remove(msg)
                    except ValueError:
                        pass
                thought = a.think_postprocess(
                    think_result.get("content", "")
                )
                token_usage = think_result.get("token_usage", {})
                reasoning_content = think_result.get("reasoning_content")

                step.thought = thought
                step.token_usage = token_usage
                if think_result.get("compaction_notice"):
                    step.notices.append(think_result["compaction_notice"])
                if think_result.get("memory_notice"):
                    step.notices.append(think_result["memory_notice"])

                # ── degeneracy guard (2026-09-04, 18:39 live run) ──
                # Abort at the end of the FIRST degenerate think round
                # instead of letting the model echo one line until the
                # wall-clock cap: FAILED terminal step, truncated thought,
                # stop_reason="degenerate_loop" (not resumable — resuming
                # would re-seed the loop from the stored history). Checked
                # on the RAW content: think_postprocess collapses repeats,
                # which would hide the loop from the guard.
                raw_content = think_result.get("content", "") or ""
                if a._looks_degenerate(raw_content):
                    step.thought = (
                        thought[:3000] + "\n...[repetition loop truncated]"
                    )
                    step.output = (
                        "Run aborted: the model entered a repetition loop "
                        "in its reasoning and made no real tool calls "
                        "during the loop. Nothing was written. Re-run with "
                        "a different model or reasoning setting."
                    )
                    step.duration_ms = (time.time() - step_start) * 1000
                    a.state.stop_reason = "degenerate_loop"
                    a.state.add_step(step)
                    a.state.status = AgentStatus.FAILED
                    run.collected_steps.append(step)
                    yield step
                    await a._finalize_run_memory()
                    return

                # ── token-budget offer-flow (AC-3.17) ──
                if a._check_budget(token_usage):
                    stop = await self._token_budget_stop(
                        step, run, token_usage, step_start
                    )
                    if stop:
                        yield step
                        await a._finalize_run_memory()
                        return
                    # granted: continue with the raised ceiling

                parsed_tool_calls = a._parse_tool_calls(
                    think_result.get("tool_calls", [])
                )

                # ── decode: terminal / reject / act ──
                outcome = await self._decode(
                    step, run, thought, parsed_tool_calls,
                    reasoning_content, step_start,
                )
                if outcome == "yielded_continue":
                    yield step
                    continue
                if outcome == "terminal":
                    yield step
                    await a._finalize_run_memory()
                    return

                # ── ACT (first tool call only) ──
                tc = parsed_tool_calls[0]
                step.action = tc["name"]
                step.action_input = tc["arguments"]
                step.status = AgentStatus.ACTING

                call_key = step.action + "\x00" + json.dumps(
                    step.action_input or {}, sort_keys=True, default=str
                )

                # Repeat-call nudge (exact duplicate).
                if call_key in run.executed_calls:
                    step.observation = a._REPEAT_NUDGE_TEMPLATE.format(
                        action=step.action,
                        earlier=run.executed_calls[call_key],
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    a.state.add_step(step)
                    run.collected_steps.append(step)
                    yield step
                    self._append_tool_history(
                        run, thought, step, reasoning_content
                    )
                    # Legacy fidelity: react's nudge/loop-detect paths
                    # break out of the tool loop into the tail record,
                    # which records the (already-recorded) step a second
                    # time. Replicated exactly — the stream shape (and
                    # the tests) depend on it.
                    step.duration_ms = (time.time() - step_start) * 1000
                    a.state.add_step(step)
                    run.collected_steps.append(step)
                    continue

                # Loop detection (AC-3.12).
                if a.enable_loop_detection and a._loop_detector.observe(
                    step.action, step.action_input
                ):
                    step.observation = (
                        f"Loop detected: action '{step.action}' "
                        f"with same input repeated {a.loop_threshold} times. "
                        f"Trying alternative approach."
                    )
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    a.state.add_step(step)
                    run.collected_steps.append(step)
                    yield step
                    a._loop_detector.reset()
                    run.messages.append({
                        "role": "user",
                        "content": (
                            f"You seem to be repeating the same action. "
                            f"Try a different approach to achieve: {goal}"
                        ),
                    })
                    # Legacy fidelity: same tail double-record as the
                    # repeat-nudge path above.
                    step.duration_ms = (time.time() - step_start) * 1000
                    a.state.add_step(step)
                    run.collected_steps.append(step)
                    continue

                if self.yield_acting:
                    step.status = AgentStatus.ACTING
                    yield step

                # Pre-tool steering checkpoint.
                if a._drain_pending_instructions(run.messages):
                    reconsider = await a._think(run.messages, tools)
                    reconsidered = a._parse_tool_calls(
                        reconsider.get("tool_calls", [])
                    )
                    if reconsidered:
                        new_call = reconsidered[0]
                        step.action = new_call.get("action", step.action)
                        step.action_input = new_call.get(
                            "input", step.action_input
                        )

                # ── OBSERVE: execute ──
                step.status = AgentStatus.OBSERVING
                success, output, error = await a._execute_tool_call(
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

                if success or self.record_failed_calls:
                    run.executed_calls[call_key] = (
                        step.observation or ""
                    )[:500]
                if success and step.action in a._MUTATING_TOOL_ACTIONS:
                    a._invalidate_read_cache(
                        run.executed_calls, step.action_input
                    )

                if self.yield_observing:
                    yield step

                # ── strategy post-observe (reflective's REFLECT) ──
                terminal = await self._post_observe(
                    step, run, thought, reasoning_content, step_start
                )
                if terminal == "terminal":
                    yield step
                    await a._finalize_run_memory()
                    return
                if terminal == "yielded_continue":
                    yield step
                    continue
                # "appended": react default — history already appended.

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.error = f"{type(e).__name__}: {e}"
                err_text = (
                    f"Error: {type(e).__name__}: {e}"
                    if getattr(a, "error_include_type_name", True)
                    else f"Error: {e}"  # legacy reflective format
                )
                step.observation = err_text
                step.duration_ms = (time.time() - step_start) * 1000
                a.state.add_step(step)
                a.state.status = AgentStatus.FAILED
                run.collected_steps.append(step)
                yield step
                if run.step_num < run.override_max_steps:
                    run.messages.append({
                        "role": "user",
                        "content": (
                            f"The previous step failed: {step.observation}\n"
                            f"Please try a different approach."
                        ),
                    })
                    continue
                # At the cap: fall through to the top-of-loop extension
                # offer.

        # ── cap exhausted: synthesize the final FAILED step ──
        if (not run.collected_steps
                or run.collected_steps[-1].status != AgentStatus.COMPLETED):
            final_step = a._synthesize_cap_failure(
                goal, run.override_max_steps, run.collected_steps,
                run.run_start,
            )
            yield final_step

        await a._finalize_run_memory()

    # ── decode: BLOCKED / FINAL_ANSWER / no-tool / guards ──────────

    async def _decode(
        self, step, run, thought, parsed_tool_calls,
        reasoning_content, step_start,
    ) -> str:
        """Returns 'terminal' | 'yielded_continue' | 'act'."""
        a = self.a
        goal = run.goal

        if self.check_blocked_before_final:
            blocked = a._extract_blocked(thought)
            if blocked is not None:
                a._complete_terminal_step(
                    step, blocked, run.collected_steps, step_start,
                    stop_reason="blocked",
                )
                return "terminal"

        if _FINAL_ANSWER_RE.search(thought):
            final = re.split(_FINAL_ANSWER_RE, thought)[-1].strip()
            final = final.strip("`'\"")
            if a._needs_file_action(goal) and not a._has_successful_write():
                a._reject_with_observation(
                    step, a._FILE_ACTION_GUARD_OBSERVATION,
                    run.messages, run.collected_steps, thought, step_start,
                    reasoning_content=reasoning_content,
                )
                return "yielded_continue"
            verification_nudge = a._verification_nudge()
            if verification_nudge is not None:
                a._reject_with_observation(
                    step, verification_nudge,
                    run.messages, run.collected_steps, thought, step_start,
                    reasoning_content=reasoning_content,
                )
                return "yielded_continue"
            a._complete_terminal_step(
                step, final, run.collected_steps, step_start,
                stop_reason="completed",
            )
            return "terminal"

        if not parsed_tool_calls:
            if not self.check_blocked_before_final:
                blocked = a._extract_blocked(thought)
                if blocked is not None:
                    a._complete_terminal_step(
                        step, blocked, run.collected_steps, step_start,
                        stop_reason="blocked",
                    )
                    return "terminal"

            if (a._looks_like_leaked_markup(thought)
                    and run.markup_nudges < _MAX_MARKUP_NUDGES):
                run.markup_nudges += 1
                a._reject_with_observation(
                    step, a._MARKUP_NUDGE_OBSERVATION,
                    run.messages, run.collected_steps, thought, step_start,
                    reasoning_content=None, include_reasoning=False,
                )
                return "yielded_continue"

            if a._needs_file_action(goal) and not a._has_successful_write():
                a._reject_with_observation(
                    step, a._FILE_ACTION_GUARD_OBSERVATION,
                    run.messages, run.collected_steps, thought, step_start,
                    reasoning_content=reasoning_content,
                )
                return "yielded_continue"

            verification_nudge = a._verification_nudge()
            if verification_nudge is not None:
                a._reject_with_observation(
                    step, verification_nudge,
                    run.messages, run.collected_steps, thought, step_start,
                    reasoning_content=reasoning_content,
                )
                return "yielded_continue"

            a._complete_terminal_step(
                step, a._strip_leaked_markup(thought),
                run.collected_steps, step_start,
            )
            return "terminal"

        return "act"

    # ── token-budget offer-flow ────────────────────────────────────

    async def _token_budget_stop(
        self, step, run, token_usage, step_start
    ) -> bool:
        a = self.a
        used = a.state.total_tokens + token_usage.get("total_tokens", 0)
        grant = await a._offer_continue(
            reason="max_tokens",
            goal=run.goal,
            progress=f"{used} / {a.max_token_budget} tokens",
        )
        if grant["continue"]:
            a.max_token_budget += grant["amount"]
            run.messages.append({
                "role": "user",
                "content": (
                    f"The user granted {grant['amount']:,} more "
                    f"tokens ({a.max_token_budget:,} total). "
                    f"Focus on completing the goal."
                ),
            })
            return False
        step.status = AgentStatus.FAILED
        step.error = (
            f"Token budget exceeded: {used} > {a.max_token_budget}"
        )
        if a.state:
            a.state.budget_exceeded = True
            a.state.status = AgentStatus.FAILED
            a.state.stop_reason = "max_tokens"
        step.duration_ms = (time.time() - step_start) * 1000
        a.state.add_step(step)
        run.collected_steps.append(step)
        return True

    # ── history + post-observe dispatch ────────────────────────────

    def _append_tool_history(
        self, run, thought, step, reasoning_content
    ) -> None:
        assistant_msg = {
            "role": "assistant",
            "content": thought,
            "tool_calls": self.a._format_tool_calls_for_history(step),
        }
        if reasoning_content:
            assistant_msg["reasoning_content"] = reasoning_content
        run.messages.append(assistant_msg)
        run.messages.append({
            "role": "tool",
            "tool_call_id": f"call_{run.step_num}",
            "content": step.observation or "",
        })

    async def _post_observe(
        self, step, run, thought, reasoning_content, step_start
    ) -> str:
        """Strategy hook. Default (react): append history, record step.

        Returns 'appended' (driver records the step) | 'terminal' |
        'yielded_continue' (strategy fully handled the step).
        """
        a = self.a
        if hasattr(a, "post_observe"):
            return await a.post_observe(
                step, run, thought, reasoning_content, step_start,
                engine=self,
            )
        self._append_tool_history(run, thought, step, reasoning_content)
        step.duration_ms = (time.time() - step_start) * 1000
        a.state.add_step(step)
        run.collected_steps.append(step)
        return "appended"


__all__ = ["AgentLoopEngine", "RunState"]
