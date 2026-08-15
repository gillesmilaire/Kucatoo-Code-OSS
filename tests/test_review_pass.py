"""
Independent post-run review pass (Argus §3.2) — offline tests.

Covers:
- ``build_review_input``: typed trace summary includes goal / mission
  verification criteria / files written / verifier evidence / tool-error
  count / final answer excerpt, excludes the system prompt and message
  history, and is bounded to ~4000 chars.
- ``run_review``: strict JSON parse, prose-wrapped JSON, markdown-fenced
  JSON, invalid verdict, and total garbage -> fail-open "done" +
  ``review_error``.
- ``resolve_review_model_id``: explicit override wins; otherwise cheapest
  configured chat model by combined per-1K cost.
- ``_agent_run_async`` integration: enabled + self-claimed completion ->
  reviewer runs, verdict lands in state.context before the trace is
  recorded, review_source="independent", and a ``review`` SSE event is
  emitted before the terminal ``done``; disabled -> review_source="self"
  and no reviewer call; blocked runs skip the reviewer entirely.

Everything is offline: scripted FakeAdapters (test_blocked_state.py
style) and monkeypatched recorders.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.agents.dtos import (
    AgentState,
    AgentStatus,
    AgentStep,
    MissionContract,
)
from model_harness.agents.review import (
    build_review_input,
    resolve_review_model_id,
    run_review,
)
from model_harness.core.config import ProviderConfig
from model_harness.web import routes_query


# ------------------------------------------------------------------ #
# Shared fakes (test_blocked_state.py style)
# ------------------------------------------------------------------ #

def _provider(model_id: str, cost_in: float = 0.001, cost_out: float = 0.002):
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=cost_in,
        cost_per_1k_output=cost_out,
        max_context_window=128_000,
    )


class FakeAdapter:
    """Offline adapter: pops scripted responses."""

    def __init__(self, responses: Optional[list[Any]] = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append(messages or [])
        content = self._responses.pop(0) if self._responses else "{}"
        return {
            "content": content,
            "tool_calls": [],
            "token_usage": {"prompt_tokens": 10, "completion_tokens": 5,
                            "total_tokens": 15},
        }


class StubHarness:
    def __init__(self, model_id: str = "test-model") -> None:
        class _Config:
            default_model = model_id
            review_pass_enabled = False
            review_model_id = None

        self.config = _Config()
        self.registry = {model_id: _provider(model_id)}
        self.memory_systems = None


def _state(**kwargs) -> AgentState:
    state = AgentState(goal="Write hello.py printing hello")
    for key, value in kwargs.items():
        setattr(state, key, value)
    return state


# ------------------------------------------------------------------ #
# build_review_input
# ------------------------------------------------------------------ #

class TestBuildReviewInput:
    def test_includes_goal_criteria_files_verifier(self):
        state = _state(
            stop_reason="completed",
            mission=MissionContract(
                intent="Write hello.py printing hello",
                objective="Write hello.py printing hello",
                verification_criteria=["hello.py exists", "prints hello"],
            ),
            steps=[
                AgentStep(step_number=1, action="write_file",
                          action_input={"path": "hello.py"},
                          status=AgentStatus.COMPLETED),
                AgentStep(step_number=2, action="run_python_script",
                          action_input={"path": "hello.py"},
                          status=AgentStatus.COMPLETED),
                AgentStep(step_number=3, action="read_file",
                          action_input={"path": "missing.txt"},
                          error="not found",
                          status=AgentStatus.FAILED),
                AgentStep(step_number=4, output="Done — hello.py prints hello",
                          status=AgentStatus.COMPLETED),
            ],
        )
        summary = build_review_input(state)
        assert "Write hello.py printing hello" in summary
        assert "hello.py exists" in summary
        assert "prints hello" in summary
        assert "write_file: hello.py" in summary
        assert "run_python_script: pass" in summary
        assert "Tool errors: 1" in summary
        assert "Stop reason: completed" in summary
        assert "Done — hello.py prints hello" in summary

    def test_verifier_failure_marked_fail(self):
        state = _state(steps=[
            AgentStep(step_number=1, action="run_tests",
                      action_input={}, error="3 failed",
                      status=AgentStatus.FAILED),
        ])
        assert "run_tests: FAIL" in build_review_input(state)

    def test_no_verifier_evidence_says_so(self):
        state = _state(steps=[])
        assert "no verifier-class tool ran" in build_review_input(state)

    def test_no_system_prompt_or_history(self):
        state = _state(steps=[
            AgentStep(step_number=1, thought="secret chain-of-thought",
                      status=AgentStatus.COMPLETED),
        ])
        summary = build_review_input(state)
        assert "secret chain-of-thought" not in summary
        assert "system" not in summary.lower()

    def test_bounded_length(self):
        state = _state(
            goal="x" * 9000,
            steps=[
                AgentStep(step_number=i, action="write_file",
                          action_input={"path": f"f{i}.py"},
                          output="y" * 5000,
                          status=AgentStatus.COMPLETED)
                for i in range(50)
            ],
        )
        summary = build_review_input(state)
        assert len(summary) <= 4100  # 4000 cap + truncation marker


# ------------------------------------------------------------------ #
# resolve_review_model_id
# ------------------------------------------------------------------ #

class TestResolveReviewModel:
    def test_override_wins(self):
        harness = StubHarness()
        assert resolve_review_model_id(harness, override="fancy-model") == "fancy-model"

    def test_cheapest_chat_model(self):
        harness = StubHarness()
        harness.registry = {
            "expensive": _provider("expensive", 0.01, 0.03),
            "cheap": _provider("cheap", 0.0005, 0.001),
        }
        assert resolve_review_model_id(harness) == "cheap"

    def test_no_registry_returns_none(self):
        class _NoRegistry:
            registry = None
        assert resolve_review_model_id(_NoRegistry()) is None


# ------------------------------------------------------------------ #
# run_review
# ------------------------------------------------------------------ #

class TestRunReview:
    async def test_strict_json(self):
        adapter = FakeAdapter([
            '{"verdict": "continue", "issues": ["no tests ran"],'
            ' "next_action": "run the test suite"}'
        ])
        result = await run_review(_state(), adapter, model_id="cheap")
        assert result["verdict"] == "continue"
        assert result["issues"] == ["no tests ran"]
        assert result["next_action"] == "run the test suite"
        assert result["review_model"] == "cheap"
        assert "review_error" not in result
        # The reviewer sees the typed summary, not a system-prompt leak.
        prompt = adapter.calls[0][-1]["content"]
        assert "Goal:" in prompt

    async def test_prose_wrapped_json(self):
        adapter = FakeAdapter([
            'Here is my verdict:\n{"verdict": "blocked", "issues": [],'
            ' "next_action": "clarify the goal"}\nHope that helps.'
        ])
        result = await run_review(_state(), adapter)
        assert result["verdict"] == "blocked"
        assert result["next_action"] == "clarify the goal"

    async def test_markdown_fenced_json(self):
        adapter = FakeAdapter([
            '```json\n{"verdict": "done", "issues": [],'
            ' "next_action": ""}\n```'
        ])
        result = await run_review(_state(), adapter)
        assert result["verdict"] == "done"

    async def test_garbage_fails_open(self):
        adapter = FakeAdapter(["I have no idea what happened here."])
        result = await run_review(_state(), adapter)
        assert result["verdict"] == "done"
        assert result["issues"] == ["review unparseable"]
        assert result["review_error"] is True

    async def test_invalid_verdict_fails_open(self):
        adapter = FakeAdapter([
            '{"verdict": "maybe", "issues": [], "next_action": ""}'
        ])
        result = await run_review(_state(), adapter)
        assert result["verdict"] == "done"
        assert result["review_error"] is True

    async def test_call_exception_fails_open(self):
        class _Boom:
            async def chat_complete(self, **kwargs):
                raise RuntimeError("network down")
        result = await run_review(_state(), _Boom())
        assert result["verdict"] == "done"
        assert result["review_error"] is True

    async def test_plain_callable_accepted(self):
        async def review_fn(prompt: str) -> str:
            assert "Goal:" in prompt
            return '{"verdict": "done", "issues": [], "next_action": ""}'
        result = await run_review(_state(), review_fn)
        assert result["verdict"] == "done"


# ------------------------------------------------------------------ #
# _agent_run_async integration
# ------------------------------------------------------------------ #

class _FakeAgent:
    """Stand-in for a finished agent run."""

    def __init__(self, state: AgentState, review_adapter) -> None:
        self.state = state
        self.model_id = "test-model"
        self.max_time_sec = 0.0
        self.confirmation_handler = None
        self.question_handler = None
        self._pending_cap_warnings: list = []
        self._review_adapter = review_adapter
        self._messages: list = []

    def _get_adapter(self, model_id):
        return self._review_adapter


class _FakeFramework:
    default_agent_type = "reflective"

    def __init__(self, agent: _FakeAgent, steps: list[AgentStep]) -> None:
        self._agent = agent
        self._steps = steps

    def create_agent(self, **kwargs):
        return self._agent

    async def run_agent_streaming(self, agent, prompt, **kwargs):
        for step in self._steps:
            yield step


def _completed_state(stop_reason: str = "completed") -> AgentState:
    return _state(
        status=AgentStatus.COMPLETED,
        stop_reason=stop_reason,
        steps=[
            AgentStep(step_number=1, action="write_file",
                      action_input={"path": "hello.py"},
                      status=AgentStatus.COMPLETED),
            AgentStep(step_number=2, output="All done",
                      status=AgentStatus.COMPLETED,
                      token_usage={"prompt_tokens": 10,
                                   "completion_tokens": 5,
                                   "total_tokens": 15}),
        ],
    )


@pytest.fixture
def captured(monkeypatch, tmp_path):
    """Capture trace/stats records; keep the run fully offline."""
    store = {"traces": [], "stats": [], "history": []}
    # S4.3 split: _agent_run_async resolves these in agent_runs.
    from model_harness.web import agent_runs as agent_runs_mod
    monkeypatch.setattr(
        agent_runs_mod, "_record_trace",
        lambda entry: store["traces"].append(entry),
    )
    monkeypatch.setattr(
        agent_runs_mod, "record_workspace_stats",
        lambda entry: store["stats"].append(entry),
    )
    monkeypatch.setattr(
        agent_runs_mod, "_record_history",
        lambda entry: store["history"].append(entry),
    )
    monkeypatch.setattr(agent_runs_mod, "schedule_mining", lambda *a, **k: None)
    return store


async def _drive(harness, agent, steps) -> list[dict]:
    af = _FakeFramework(agent, steps)
    harness.agent_framework = af
    events: list[dict] = []
    agen = routes_query._agent_run_async(
        harness, "Write hello.py printing hello",
        model_id="test-model", agent_type="reflective", tools=None,
        max_steps=10,
    )
    async for raw in agen:
        for line in raw.strip().splitlines():
            line = line.strip()
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


class TestRouteIntegration:
    async def test_enabled_completed_run_records_review(self, captured):
        harness = StubHarness()
        harness.config.review_pass_enabled = True
        adapter = FakeAdapter([
            '{"verdict": "continue", "issues": ["no verifier ran"],'
            ' "next_action": "run hello.py to confirm output"}'
        ])
        state = _completed_state()
        agent = _FakeAgent(state, adapter)

        events = await _drive(harness, agent, state.steps)

        # Reviewer was called exactly once.
        assert len(adapter.calls) == 1
        # Verdict landed in state.context BEFORE the trace was recorded.
        assert state.context["review"]["verdict"] == "continue"
        assert state.context["review_source"] == "independent"
        assert captured["traces"], "expected a trace record"
        trace_ctx = captured["traces"][0]["state"]["context"]
        assert trace_ctx["review"]["verdict"] == "continue"
        assert trace_ctx["review_source"] == "independent"
        # Workspace stats carry the review fields.
        assert captured["stats"][0]["review_verdict"] == "continue"
        assert captured["stats"][0]["review_source"] == "independent"
        # SSE: review event arrives before the terminal done event.
        names = [e["event"] for e in events]
        assert "review" in names
        assert names.index("review") < names.index("done")
        review_evt = events[names.index("review")]["data"]
        assert review_evt["verdict"] == "continue"
        assert review_evt["issues"] == 1
        assert review_evt["next_action"] == "run hello.py to confirm output"

    async def test_disabled_records_self_source(self, captured):
        harness = StubHarness()  # review_pass_enabled = False
        adapter = FakeAdapter([
            '{"verdict": "blocked", "issues": [], "next_action": "x"}'
        ])
        state = _completed_state()
        agent = _FakeAgent(state, adapter)

        events = await _drive(harness, agent, state.steps)

        assert adapter.calls == []  # reviewer never called
        assert state.context["review_source"] == "self"
        assert "review" not in state.context
        assert captured["traces"][0]["state"]["context"]["review_source"] == "self"
        assert captured["stats"][0]["review_source"] == "self"
        assert captured["stats"][0]["review_verdict"] is None
        names = [e["event"] for e in events]
        assert "review" not in names

    async def test_blocked_run_skips_reviewer(self, captured):
        harness = StubHarness()
        harness.config.review_pass_enabled = True
        adapter = FakeAdapter([
            '{"verdict": "done", "issues": [], "next_action": ""}'
        ])
        state = _completed_state(stop_reason="blocked")
        agent = _FakeAgent(state, adapter)

        events = await _drive(harness, agent, state.steps)

        assert adapter.calls == []  # no self-claimed success -> no review
        assert "review" not in state.context
        names = [e["event"] for e in events]
        assert "review" not in names

    async def test_reviewer_failure_never_breaks_run(self, captured):
        harness = StubHarness()
        harness.config.review_pass_enabled = True

        class _Boom:
            async def chat_complete(self, **kwargs):
                raise RuntimeError("reviewer exploded")

        state = _completed_state()
        agent = _FakeAgent(state, _Boom())

        events = await _drive(harness, agent, state.steps)

        # Fail-open: run still completes, verdict defaults to done.
        names = [e["event"] for e in events]
        assert "done" in names
        assert state.context["review"]["verdict"] == "done"
        assert state.context["review"]["review_error"] is True
        assert state.context["review_source"] == "independent"
