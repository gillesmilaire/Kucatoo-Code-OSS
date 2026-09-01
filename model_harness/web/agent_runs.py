"""Agent-run wiring — creates the agent, installs the permission/question handlers, merges the step stream into the SSE queue, drains cap warnings, records done-event stats and the resume-after-cap history; plus the review pass and plan-file writer (S4.3 split; moved verbatim)."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any

from flask import Response, g, has_request_context, jsonify, request, stream_with_context

from model_harness import feature_flags
from model_harness.agents.modes import AgentMode, parse_mode
from model_harness.core.interfaces import HarnessError
from model_harness.skilldag import enrich_with_skilldag, schedule_mining
from model_harness.web import clients as clients_store
from model_harness.web import guests
from model_harness.web.permissions import (
    DEFAULT_TIMEOUT_SEC,
    live_agent_runs,
    permission_manager,
)
from model_harness.web.memory_proposals import extract_memory_proposal
from model_harness.web.runtime import stream
from model_harness.web.sessions import get_agent_message_store, get_session_store
from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    _record_history,
    _record_trace,
    get_harness,
    self_workspace_active,
)
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

from model_harness.web.query_gates import (  # noqa: E402
    _history_workspace,
    _stats_model_settings,
)

logger = logging.getLogger(__name__)


async def _maybe_run_review(harness, agent) -> dict | None:
    """Independent post-run review pass (Argus §3.2) — observational only.

    Runs only when the pass is enabled (config ``review_pass_enabled``)
    AND the run terminated COMPLETED with ``stop_reason == "completed"``
    (a self-claimed success — blocked/failed/cap-hit runs are skipped).
    Records ``review_source`` on the run state either way ("independent"
    when the reviewer ran, "self" otherwise) so the trace shows whose
    completion claim the run carries. Fail-open: any reviewer failure is
    contained inside ``run_review``; an unexpected error here logs and
    returns None, never breaking the run. A "continue" verdict does NOT
    resume the run.
    """
    state = getattr(agent, "state", None)
    if state is None or not hasattr(state, "context"):
        return None
    cfg = getattr(harness, "config", None)
    enabled = bool(getattr(cfg, "review_pass_enabled", False))
    flag = feature_flags.get_flag("review_pass_enabled")
    if flag is not None:
        enabled = flag
    status = getattr(state, "status", None)
    status_val = status.value if hasattr(status, "value") else str(status)
    claimed_success = (
        status_val == "completed"
        and getattr(state, "stop_reason", None) == "completed"
    )
    if not (enabled and claimed_success):
        state.context["review_source"] = "self"
        return None
    try:
        from model_harness.agents.review import (
            resolve_review_model_id,
            run_review,
        )
        model_id = resolve_review_model_id(
            harness, override=getattr(cfg, "review_model_id", None)
        )
        if not model_id:
            state.context["review_source"] = "self"
            return None
        adapter = agent._get_adapter(model_id)
        result = await run_review(state, adapter, model_id=model_id)
        state.context["review"] = result
        state.context["review_source"] = "independent"
        return result
    except Exception:
        logger.warning("Review pass failed", exc_info=True)
        state.context["review_source"] = "self"
        return None




def _write_plan_file(content: str) -> str | None:
    """Write plan-mode output to the next ``Plan-N.md`` in the workspace
    root. Returns the file name written, or None on any filesystem error
    (fail-open — plan persistence must never break the run)."""
    from model_harness.tools.ported import common as ported_common

    try:
        root = ported_common.get_workspace_root()
        highest = -1
        for child in root.iterdir():
            m = _PLAN_FILE_RE.match(child.name)
            if m:
                highest = max(highest, int(m.group(1)))
        name = f"Plan-{highest + 1}.md"
        (root / name).write_text(content, encoding="utf-8")
        return name
    except OSError as e:
        logger.warning("Could not write plan file: %s", e)
        return None




async def _agent_run_async(
    harness, prompt, *, model_id, agent_type, tools, max_steps,
    max_time_sec=0.0,
    mode=AgentMode.WRITE_TEST, auto_confirm=False,
    images=None, reasoning_effort=None, thinking=None,
    context_block="", session_id=None,
    prior_messages: list[dict] | None = None,
):
    """Stream agent steps, then emit the assembled output as a content event.

    Permission/question flow: when the agent hits a confirmation-gated tool
    (and ``auto_confirm`` is off) or a PLAN-mode agent calls ``ask_user``,
    the handler installed below creates a PermissionManager request, pushes
    an SSE ``permission_request``/``question`` event onto the stream queue,
    and waits for the user's response via ``asyncio.to_thread`` — the
    background asyncio loop is never blocked. Approval re-executes the tool
    confirmed; denial/timeout feeds "User denied <action>" back to the agent.

    The step iteration is pumped through an asyncio.Queue (rather than a
    plain ``async for``) so those mid-run SSE events can be yielded while
    the agent coroutine is parked waiting for the user.
    """
    import asyncio
    import time

    af = harness.agent_framework
    if af is None:
        raise HarnessError(
            code="NO_AGENT_FRAMEWORK",
            message="No agent framework is plugged in.",
            phase="H0",
        )

    started = time.time()
    # Context files: the agent constructors have no append-to-system-prompt
    # hook (a system_prompt override would REPLACE the agent's default
    # prompt), so the block is prepended to the user goal instead.
    if context_block:
        prompt = f"{context_block}\n\n{prompt}"
    agent = af.create_agent(
        agent_type=agent_type or getattr(af, "default_agent_type", "reflective"),
        model_id=model_id,
        max_steps=max_steps,
        max_time_sec=max_time_sec,
        mode=mode,
        auto_confirm_tools=auto_confirm,
        images=images,
        reasoning_effort=reasoning_effort,
        thinking=thinking,
    )
    # H8 wiring (2026-08-15): identified callers get their preference
    # context injected by the user-profile prompt section. Fail-open —
    # anonymous / KUCATOO_API_TOKEN runs simply skip the section.
    if has_request_context():
        agent.user_id = getattr(g, "clerk_user_id", "") or ""

    # Register the live agent keyed by session so the auto-approve
    # route can flip auto_confirm_tools mid-run (the agent reads it at
    # every tool call); removed in the finally at the end of this
    # generator.
    if session_id:
        live_agent_runs.register(session_id, agent)

    try:
        # Merged stream queue: ("step", AgentStep) from the agent loop,
        # ("sse", str) from the permission/question handlers, ("error", exc)
        # and ("done", None) as terminal markers.
        q: asyncio.Queue = asyncio.Queue()

        # Installed unconditionally (not only when auto_confirm is off):
        # the auto-approve toggle can be switched OFF mid-run, and gated
        # tools then need this handler to ask the user.
        async def _confirmation_handler(tool_name, arguments):
            detail = jsonify_safe(arguments)
            request_id = permission_manager.create(
                kind="permission", action=tool_name, detail=detail,
            )
            q.put_nowait(("sse", sse_event("permission_request", {
                "request_id": request_id,
                "action": tool_name,
                "detail": detail,
            })))
            response = await asyncio.to_thread(
                permission_manager.wait, request_id, DEFAULT_TIMEOUT_SEC
            )
            return bool(response and response.get("approved"))

        agent.confirmation_handler = _confirmation_handler

        # Install the question handler in ALL modes (not just PLAN) so
        # agents can ask clarifying questions during write runs too.
        async def _question_handler(question, choices, multi):
            request_id = permission_manager.create(
                kind="question", action="ask_user", detail=question,
                choices=choices, multi=multi,
            )
            q.put_nowait(("sse", sse_event("question", {
                "request_id": request_id,
                "text": question,
                "choices": choices,
                "multi": multi,
            })))
            response = await asyncio.to_thread(
                permission_manager.wait, request_id, DEFAULT_TIMEOUT_SEC
            )
            if response is None:
                return None
            return response.get("answer")

        agent.question_handler = _question_handler

        # Bandwidth tool gate: refuse heavy tool work once the month's
        # egress allowance is spent (chat/inference stays open). The
        # subscriber row is captured here (request context) and reused; the
        # egress is read live per call so an in-flight download counts.
        clerk_user_id = getattr(g, "clerk_user_id", "") if has_request_context() else ""
        subscriber_row = clients_store.find_client(clerk_user_id) if clerk_user_id else None
        bandwidth_warned = False

        async def _tool_gate(tool_name):
            nonlocal bandwidth_warned
            if not clerk_user_id or subscriber_row is None:
                return True, ""
            from model_harness.web import subscriber_limits
            allowed, message = subscriber_limits.bandwidth_tool_gate(
                clerk_user_id, subscriber_row)
            # In-stream warn: once the 80% band is crossed (and before the
            # hard tool block), queue a cap_warning so the UI beeps/speaks/
            # toasts. Fired once per run.
            if allowed and not bandwidth_warned:
                snap = subscriber_limits.bandwidth_snapshot(
                    clerk_user_id, subscriber_row, live=True)
                if snap["warn"]:
                    bandwidth_warned = True
                    agent._pending_cap_warnings.append({
                        "kind": "bandwidth",
                        "pct": snap["pct"] / 100.0,
                        "message": (
                            f"{snap['pct']}% of your {snap['tier']} bandwidth"
                            " allowance is used — tool downloads may be"
                            " limited once you hit 100%."
                        ),
                    })
            return allowed, message

        agent.tool_gate_handler = _tool_gate

        async def _pump() -> None:
            try:
                run_kwargs = {}
                if prior_messages:
                    run_kwargs["prior_messages"] = prior_messages
                async for step in af.run_agent_streaming(agent, prompt, **run_kwargs):
                    q.put_nowait(("step", step))
            except Exception as exc:
                q.put_nowait(("error", exc))
            finally:
                q.put_nowait(("done", None))

        pump_task = asyncio.ensure_future(_pump())

        final_output_parts: list[str] = []
        last_step: Any = None
        # Per-run token usage accumulated from the steps' token_usage dicts
        # (keyed by step_number — the react agent re-yields the same step on
        # the ACTING -> OBSERVING transition, so last write wins). Using the
        # run's own steps avoids agent.state.total_tokens, which is a LIFETIME
        # cumulative counter for reused agent instances.
        step_tokens: dict = {}

        try:
            # Track which step+action we've already emitted a tool_call for. The
            # react agent yields the SAME step object twice (ACTING, then
            # OBSERVING) — without dedup we'd emit duplicate tool_call events.
            emitted_tool_calls: set[tuple] = set()
            # Dedupe bookkeeping for the step/thought feed (see below).
            emitted_step_status: dict = {}
            emitted_thoughts: dict = {}
            while True:
                kind, payload = await q.get()
                if kind == "done":
                    break
                if kind == "error":
                    yield sse_event("error", str(payload))
                    return
                if kind == "sse":
                    yield payload
                    continue
                step = payload
                last_step = step
                tu = getattr(step, "token_usage", None)
                if tu:
                    step_tokens[getattr(step, "step_number", id(step))] = tu
                status = getattr(step, "status", None)
                status_val = status.value if hasattr(status, "value") else str(status)
                step_n = getattr(step, "step_number", None)
                # AgentStep → events. Emit a thought/observation/step feed.
                # Steps are yielded several times (ACTING, then OBSERVING
                # with the result); emitting the full payload each time
                # duplicated every thought/reflection block in the trace.
                # So: 'step' events only on status transitions, and
                # 'thought' events only for content not emitted before
                # (a grown thought — e.g. an appended reflection — emits
                # just its new suffix).
                sd = step.to_dict() if hasattr(step, "to_dict") else None
                if sd and emitted_step_status.get(step_n) != status_val:
                    emitted_step_status[step_n] = status_val
                    yield sse_event("step", sd)
                thought_text = getattr(step, "thought", None)
                if thought_text and emitted_thoughts.get(step_n) != thought_text:
                    prev_thought = emitted_thoughts.get(step_n)
                    if prev_thought and thought_text.startswith(prev_thought):
                        delta = thought_text[len(prev_thought):].strip()
                        if delta:
                            yield sse_event("thought", delta)
                    else:
                        yield sse_event("thought", thought_text)
                    emitted_thoughts[step_n] = thought_text
                # Only emit tool_call on the ACTING transition (first time we see
                # this step+action), never on the OBSERVING re-yield.
                if getattr(step, "action", None):
                    key = (getattr(step, "step_number", None), step.action)
                    if key not in emitted_tool_calls:
                        emitted_tool_calls.add(key)
                        yield sse_event("tool_call", {
                            "action": step.action,
                            "input": getattr(step, "action_input", None),
                        })
                # Observation only surfaces on the OBSERVING transition (when it's
                # actually been populated).
                if getattr(step, "observation", None) and status_val == "observing":
                    yield sse_event("observation", step.observation)
                # Accumulate any output chunks.
                out = getattr(step, "output", None)
                if isinstance(out, str) and out:
                    final_output_parts.append(out)
                    yield sse_event("content", out)
                # Drain any cap warnings the loop queued (time/step/token
                # thresholds crossed) → cap_warning SSE events so the UI
                # can beep + speak + toast before a hard cap lands.
                while getattr(agent, "_pending_cap_warnings", None):
                    warn = agent._pending_cap_warnings.pop(0)
                    pct = warn.get("pct")
                    yield sse_event("cap_warning", {
                        "kind": warn.get("kind", "max_time"),
                        "pct": int(pct * 100) if pct is not None else None,
                        "elapsed": warn.get("elapsed"),
                        "budget": warn.get("budget"),
                        "message": warn.get("message") or (
                            f"{int(pct * 100)}% of the time budget used "
                            f"({warn.get('elapsed', 0)}s of "
                            f"{warn.get('budget', 0):.0f}s)."
                            if pct is not None else "Time budget warning."
                        ),
                    })
        finally:
            if not pump_task.done():
                pump_task.cancel()

        # Build the aggregate result for stats (cost/tokens/model).
        elapsed = time.time() - started
        # Per-run token usage summed from this run's steps (NOT
        # agent.state.total_tokens — that is a lifetime cumulative counter for
        # reused agents and poisons per-query records).
        run_prompt_tokens = sum(
            int(t.get("prompt_tokens", 0) or 0) for t in step_tokens.values()
        )
        run_completion_tokens = sum(
            int(t.get("completion_tokens", 0) or 0) for t in step_tokens.values()
        )
        total_tokens = sum(
            int(t.get("total_tokens", 0) or 0) for t in step_tokens.values()
        )
        if not total_tokens:
            total_tokens = run_prompt_tokens + run_completion_tokens
        # Context size for the footer stat: the LAST step's prompt tokens.
        # The summed figure above is billing (each step re-sends the whole
        # conversation, so the sum counts the context N times); the last
        # step's prompt is the actual context the model saw — and it drops
        # when the agent compacts its context mid-run.
        last_tu = getattr(last_step, "token_usage", None) if last_step else None
        context_prompt = int(last_tu.get("prompt_tokens", 0) or 0) if last_tu else 0
        if not context_prompt and step_tokens:
            context_prompt = int(
                list(step_tokens.values())[-1].get("prompt_tokens", 0) or 0)
        # Guest accounting: charge the agent run against the guest's budget.
        if has_request_context() and getattr(g, "user_role", None) == "guest" and getattr(g, "guest_record", None):
            guests.record_tokens(g.guest_record["token"], total_tokens)
        model_used = model_id or getattr(agent, "model_id", "")
        # Cost is estimated from the registry per-1K rates — agent steps bypass
        # the mesh cost tracker.
        cost = 0.0
        cfg_cost = harness.registry.get(model_used) if harness else None
        if cfg_cost and total_tokens:
            cost = (
                run_prompt_tokens / 1000 * cfg_cost.cost_per_1k_input
                + run_completion_tokens / 1000 * cfg_cost.cost_per_1k_output
            )
        # Hosted trial accounting: charge the run's cost as credits against
        # the trial budget (1 credit = $0.01).
        if has_request_context() and getattr(g, "trial_user_id", None):
            clients_store.record_trial_credits(g.trial_user_id, cost)
        # Subscriber shared-key accounting: charge the estimated run cost
        # against the tier's dollar budget.
        if has_request_context() and getattr(g, "subscriber_shared", None):
            clients_store.record_subscriber_cost(g.clerk_user_id, cost)

        # SkillDAG mining (optional sidecar, fail-open, fire-and-forget):
        # mine reusable skills from the finished agent run.
        try:
            schedule_mining(prompt, "".join(final_output_parts))
        except Exception:
            pass

        # Independent post-run review pass (Argus §3.2): checks a
        # self-claimed completion against the artifact/trace evidence.
        # Must run BEFORE _record_trace so the verdict lands in the trace
        # via state.context. Observational only — never resumes the run.
        review_info = await _maybe_run_review(harness, agent)

        # Query history (fail-open): record the finished run.
        _record_history({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "mode": "agent",
            "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
            "model": model_used,
            "workspace": _history_workspace(),
            "prompt": prompt,
            "response": "".join(final_output_parts),
            "elapsed": round(elapsed, 3),
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens},
        })

        # Agent trace (fail-open): full step-by-step record of the run.
        try:
            trace_entry = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
                "model": model_used,
                "goal": prompt,
                "response": "".join(final_output_parts),
                "elapsed": round(elapsed, 3),
                "tokens": {"prompt": run_prompt_tokens,
                           "completion": run_completion_tokens,
                           "total": total_tokens},
                "state": agent.state.to_dict() if hasattr(agent, "state") else None,
                # Why the run ended + the time budget, so the Trace panel
                # and Usage aggregation can show how often each cap is hit.
                "stop_reason": (
                    getattr(agent.state, "stop_reason", None)
                    if hasattr(agent, "state") else None
                ),
                "max_time_sec": getattr(agent, "max_time_sec", 0.0),
            }
            _record_trace(trace_entry)
        except Exception:
            pass

        # Per-workspace stats (fail-open): same persistent JSONL store as
        # direct mode, aggregated by the /api/workspaces/stats endpoint.
        stats_provider, stats_temp = _stats_model_settings(
            harness, model_used, None, thinking
        )
        record_workspace_stats({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "model": model_used,
            "mode": "agent",
            "provider": stats_provider,
            "temperature": stats_temp,
            "thinking": thinking,
            "reasoning_effort": reasoning_effort,
            "prompt": (prompt or "")[:1000],
            "response": "".join(final_output_parts)[:2000],
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens,
                       "cached": 0},
            "cost_usd": cost,
            "elapsed_s": round(elapsed, 3),
            # Why the run ended + the time budget, so the Usage tab can
            # aggregate cap-hit frequency for tuning decisions.
            "stop_reason": (
                getattr(agent.state, "stop_reason", None)
                if hasattr(agent, "state") else None
            ),
            "max_time_sec": getattr(agent, "max_time_sec", 0.0),
            # Review pass outcome (Argus §3.2): verdict when the
            # independent reviewer ran, plus whose completion claim the
            # run carries ("independent" / "self").
            "review_verdict": (review_info or {}).get("verdict"),
            "review_source": (
                getattr(agent.state, "context", {}).get("review_source")
                if hasattr(agent, "state") and agent.state is not None
                else None
            ),
        })

        # Plan mode: persist the plan as Plan-N.md in the workspace root
        # (N = highest existing plan number + 1, starting at Plan-0.md).
        # Only on a successfully completed run with non-empty output.
        plan_file = None
        final_text = "".join(final_output_parts).strip()
        last_status = getattr(last_step, "status", None)
        last_status_val = (
            last_status.value if hasattr(last_status, "value") else str(last_status)
        )
        if mode == AgentMode.PLAN and last_status_val == "completed" and final_text:
            plan_file = _write_plan_file(final_text)

        # Derive the structured stop reason + resumability for the UI. A
        # cap-hit (step/token/time) leaves the run resumable so the
        # Continue button can pick up from the persisted message history.
        stop_reason = None
        resumable = False
        if hasattr(agent, "state") and agent.state is not None:
            stop_reason = getattr(agent.state, "stop_reason", None)
        if last_status_val != "completed" and session_id:
            resumable = stop_reason in ("max_steps", "max_tokens", "max_time")

        # Persist the agent's message history so a resumable stop can be
        # continued (the Continue button re-creates an agent seeded with
        # this list). Fail-open: persistence must never break the stream.
        if session_id and resumable:
            try:
                prior = list(getattr(agent, "_messages", []) or [])
                if prior:
                    get_agent_message_store().save(session_id, prior)
            except Exception:
                logger.debug("agent message persist failed", exc_info=True)

        # Surface the review verdict before the terminal done event so
        # the UI can badge a self-claimed success the reviewer disputed.
        if review_info:
            yield sse_event("review", {
                "verdict": review_info.get("verdict"),
                "issues": len(review_info.get("issues") or []),
                "issue_list": review_info.get("issues") or [],
                "next_action": review_info.get("next_action", ""),
                "review_model": review_info.get("review_model"),
                "review_error": bool(review_info.get("review_error")),
            })

        yield sse_event("done", {
            "agent_type": agent_type or getattr(af, "default_agent_type", "reflective"),
            "model_used": model_used,
            "cost_usd": cost,
            "tokens": {"prompt": run_prompt_tokens,
                       "completion": run_completion_tokens,
                       "total": total_tokens,
                       "context_prompt": context_prompt},
            "elapsed": round(elapsed, 3),
            "estimated": True,
            "plan_file": plan_file,
            "stop_reason": stop_reason,
            "resumable": resumable,
            "max_time_sec": getattr(agent, "max_time_sec", 0.0),
        })
    finally:
        if session_id:
            live_agent_runs.unregister(session_id)
