"""
Run caps (max_time_sec / max_steps / max_token_budget) + Continue + steering.

Covers the user-facing improvements to how agent runs stop and resume:
  - AgentConfig.max_time_sec round-trips through to_dict/from_dict.
  - max_time_sec stops the run with stop_reason="max_time".
  - token cap now offers Continue (was a hard stop); declining stops it
    with stop_reason="max_tokens".
  - A clean completion sets stop_reason="completed".
  - max_steps stop sets stop_reason="max_steps".
  - Steering latency: a mid-run instruction is drained before the next
    tool runs (pre-tool checkpoint), not a full step later.
  - POST /api/agent/continue resumes from persisted message history.

Reuses the MockHarness / MockChatAdapter / MockToolSystem infrastructure
from tests/test_phase3.py (same offline pattern — no real API calls).

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_run_caps.py -v
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from model_harness.agents.dtos import AgentConfig
from model_harness.agents.modes import AgentMode
from model_harness.agents.react import ReActAgent
from model_harness.agents.dtos import AgentStatus

# Reuse the offline mock infrastructure proven by the phase-3 suite.
from tests.test_phase3 import (
    MockChatAdapter,
    MockHarness,
    MockToolSystem,
    _collect_steps,
    _make_response,
    _make_tool_call,
)


# ================================================================
# (a) AgentConfig.max_time_sec plumbing
# ================================================================


class TestMaxTimeConfig:
    def test_default_is_unlimited(self):
        assert AgentConfig().max_time_sec == 0.0

    def test_roundtrip(self):
        cfg = AgentConfig(max_time_sec=300.0)
        d = cfg.to_dict()
        assert d["max_time_sec"] == 300.0
        back = AgentConfig.from_dict(d)
        assert back.max_time_sec == 300.0

    def test_absent_key_keeps_default(self):
        back = AgentConfig.from_dict({})
        assert back.max_time_sec == 0.0

    def test_string_coerced_to_float(self):
        back = AgentConfig.from_dict({"max_time_sec": "120"})
        assert back.max_time_sec == 120.0

    def test_baseagent_accepts_and_stores_it(self):
        agent = ReActAgent(MockHarness(), max_time_sec=90.0)
        assert agent.max_time_sec == 90.0


# ================================================================
# (b) stop_reason on each exit path
# ================================================================


@pytest.fixture
def harness():
    h = MockHarness(model_id="test-model")
    h.register_model("test-model")
    return h


@pytest.fixture
def tool_system():
    ts = MockToolSystem()
    ts.add_tool(
        name="echo",
        func=lambda text: text,
        description="Echo back the text",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
    return ts


class TestStopReasons:
    def test_completion_sets_stop_reason(self, harness, tool_system):
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: all done."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system=tool_system, max_steps=5)
        _collect_steps(lambda: agent.run("Finish the task"))
        assert agent.state.stop_reason == "completed"
        assert agent.state.status == AgentStatus.COMPLETED

    def test_max_steps_sets_stop_reason(self, harness, tool_system):
        # The agent never FINAL_ANSWERs and never grants an extension
        # (no question_handler → _offer_continue returns stop).
        adapter = MockChatAdapter([
            _make_response(
                content="calling echo",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
            ),
        ] * 20)  # enough canned responses for several steps
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system=tool_system, max_steps=3)
        _collect_steps(lambda: agent.run("Never finish"))
        assert agent.state.stop_reason == "max_steps"
        assert agent.state.status == AgentStatus.FAILED


# ================================================================
# (c) max_time_sec enforcement
# ================================================================


class TestTimeCap:
    def test_time_cap_stops_run_with_reason(self, harness, tool_system):
        # Each step calls echo and never finishes. With a tiny time budget
        # the run must stop with stop_reason="max_time".
        adapter = MockChatAdapter([
            _make_response(
                content="step",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
            ),
        ] * 50)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(
            harness, tool_system=tool_system, max_steps=100, max_time_sec=0.3,
        )
        _collect_steps(lambda: agent.run("Run until the time cap"))
        assert agent.state.stop_reason == "max_time"

    def test_time_cap_off_when_zero(self, harness, tool_system):
        # max_time_sec=0 must NOT interfere with a normal completion.
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: done."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(
            harness, tool_system=tool_system, max_steps=5, max_time_sec=0,
        )
        _collect_steps(lambda: agent.run("Finish"))
        assert agent.state.stop_reason == "completed"

    def test_time_cap_continue_grants_more_time(self, harness, tool_system):
        # When the time cap fires, a question_handler returning "Continue
        # for 300 more seconds" must extend the budget so the loop keeps
        # going. We assert the continue prompt was offered and the budget
        # grew (not the final status, which is timing-dependent).
        adapter = MockChatAdapter([
            _make_response(
                content="working",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
            ),
        ] * 30)
        harness.set_adapter("test-model", adapter)
        original_budget = 0.15
        agent = ReActAgent(
            harness, tool_system=tool_system, max_steps=50,
            max_time_sec=original_budget,
        )
        granted: list = []

        async def qh(question, choices, multi):
            granted.append(choices)
            return "Continue for 300 more seconds"

        agent.question_handler = qh
        _collect_steps(lambda: agent.run("Run through the cap"))
        # The continue prompt was offered at least once.
        assert granted, "Continue prompt was never offered"
        # The budget grew by the granted amount (300s) on at least one
        # continue, proving the grant was applied.
        assert agent.max_time_sec > original_budget


# ================================================================
# (d) Token cap now offers Continue (was a hard stop)
# ================================================================


class TestTokenCapContinue:
    def test_token_cap_offers_continue_then_stops_on_decline(
        self, harness, tool_system
    ):
        # Canned responses burn tokens; the budget is tiny so the cap
        # fires early. The handler declines → stop_reason="max_tokens".
        adapter = MockChatAdapter([
            _make_response(
                content="working",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
                prompt_tokens=50,
                completion_tokens=50,
            ),
        ] * 10)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(
            harness, tool_system=tool_system, max_steps=50,
            max_token_budget=80,  # crossed after one step (50+50 > 80)
        )
        offered: list = []

        async def qh(question, choices, multi):
            offered.append(question)
            return "Stop"  # decline the continue offer

        agent.question_handler = qh
        _collect_steps(lambda: agent.run("Spend tokens"))
        assert offered, "token-cap continue prompt was never offered"
        assert agent.state.stop_reason == "max_tokens"
        assert agent.state.budget_exceeded is True

    def test_token_cap_continue_grants_more(self, harness, tool_system):
        # Decline-then-grant isn't needed; here the handler grants more
        # tokens and the model finishes on the next think.
        adapter = MockChatAdapter([
            _make_response(
                content="working",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
                prompt_tokens=50,
                completion_tokens=50,
            ),
            _make_response(content="FINAL_ANSWER: done after token grant."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(
            harness, tool_system=tool_system, max_steps=10,
            max_token_budget=80,
        )

        async def qh(question, choices, multi):
            return "Continue with 60,000 more tokens"

        agent.question_handler = qh
        _collect_steps(lambda: agent.run("Finish after token grant"))
        assert agent.state.stop_reason == "completed"


# ================================================================
# (e) Steering latency — pre-tool checkpoint
# ================================================================


class TestSteeringLatency:
    def test_instruction_drained_before_tool_executes(
        self, harness, tool_system
    ):
        # Step 1 think → tool call queued; BEFORE the tool runs, a queued
        # instruction is drained and the model gets a reconsideration
        # think in which it FINAL_ANSWERs (proving the steer landed
        # pre-tool, not a full step later).
        adapter = MockChatAdapter([
            _make_response(
                content="about to echo",
                tool_calls=[_make_tool_call("echo", {"text": "x"})],
            ),
            # Reconsideration after the steer: answer instead of tool.
            _make_response(content="FINAL_ANSWER: steering heard."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system=tool_system, max_steps=5)

        # Queue an instruction that lands during step 1's think.
        agent.pending_instructions.append("stop calling tools, just answer")

        _collect_steps(lambda: agent.run("Do something"))
        # Completed via the reconsideration, proving the steer was seen
        # before the tool execution path continued (the loop granted an
        # extra think that produced the FINAL_ANSWER).
        assert agent.state.stop_reason == "completed"
        # The steer text reached the live message history (the pre-tool
        # checkpoint drained it and the model reconsidered around it).
        steer_seen = any(
            "STEER FROM USER" in str(m.get("content", ""))
            for m in agent._messages
        )
        assert steer_seen, "steer was not drained into the message history"


# ================================================================
# (f) Resume endpoint + message persistence
# ================================================================


class TestAgentMessageStore:
    def test_save_load_roundtrip(self):
        from model_harness.web.sessions import AgentMessageStore

        store = AgentMessageStore()
        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        assert store.load("nope") is None
        store.save("s1", msgs)
        loaded = store.load("s1")
        assert loaded == msgs
        # Returns a copy (mutating it doesn't affect the store).
        loaded.append({"role": "user", "content": "more"})
        assert store.load("s1") == msgs

    def test_clear(self):
        from model_harness.web.sessions import AgentMessageStore

        store = AgentMessageStore()
        store.save("s1", [{"role": "user", "content": "x"}])
        store.clear("s1")
        assert store.load("s1") is None

    def test_singleton(self):
        from model_harness.web.sessions import get_agent_message_store

        a = get_agent_message_store()
        b = get_agent_message_store()
        assert a is b


class TestResumeWithPriorMessages:
    def test_prior_messages_seed_the_run(self, harness, tool_system):
        # When run() is given prior_messages, the agent must NOT start
        # from a fresh single-user-message history; it seeds from the
        # provided list. We assert the seeded agent reaches the canned
        # FINAL_ANSWER (so the history was used, not discarded).
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: resumed."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system=tool_system, max_steps=5)
        prior = [
            {"role": "user", "content": "original goal"},
            {"role": "assistant", "content": "did part 1"},
        ]
        _collect_steps(lambda: agent.run("continued", prior_messages=prior))
        # The prior history reached the live message list (plus the
        # continuation notice appended by the loop).
        assert agent._messages[0]["content"] == "original goal"
        assert agent._messages[1]["content"] == "did part 1"
        assert agent.state.stop_reason == "completed"
