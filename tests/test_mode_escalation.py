"""Offline tests for Phase 2 in-run mode escalation (2026-09-03).

When a tool call is blocked by the active agent mode's read-only policy, the
agent asks (via its ``mode_escalation_handler``) to switch to the minimal
mode that would allow the call. These tests drive ``BaseAgent._execute_tool_call``
directly with a fake tool system and fake handler — no model, no web layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pytest

from model_harness.agents.base import BaseAgent
from model_harness.agents.modes import AgentMode
from model_harness.tools.dtos import ToolExecutionResult

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _Config:
    default_model = "test-model"


class StubHarness:
    def __init__(self) -> None:
        self.config = _Config()


@dataclass
class _FakeTool:
    """Stand-in for the Tool objects BaseAgent passes to the tool system."""
    name: str


class FakeToolSystem:
    """Tool system whose ``execute_tool`` behavior is scripted per call.

    ``mode`` and ``confirm`` are declared explicitly (like the real
    ToolSystem) so BaseAgent's ``_execute_tool_accepts`` checks pass and the
    call kwargs are recorded.
    """

    def __init__(self, results: list[ToolExecutionResult]) -> None:
        self.results = list(results)
        self.calls: list[dict] = []
        self.tool = _FakeTool("write_file")

    async def execute_tool(self, tool_name: str, *, confirm: bool = False,
                           mode: Optional[Any] = None, **kwargs: Any):
        self.calls.append({"tool_name": tool_name, "confirm": confirm,
                           "mode": mode, **kwargs})
        return self.results.pop(0)


class _Agent(BaseAgent):
    def _default_system_prompt(self) -> str:
        return "test"

    async def run(self, goal, **kwargs):  # pragma: no cover - not exercised
        raise NotImplementedError


def _mode_blocked_result() -> ToolExecutionResult:
    return ToolExecutionResult(
        tool_name="write_file",
        success=False,
        error="Tool 'write_file' is not available in explore mode (read-only)",
        blocked_by_mode="explore",
        escalation_target="write_test",
    )


def _make_agent(mode: AgentMode = AgentMode.EXPLORE) -> _Agent:
    agent = _Agent(
        harness=StubHarness(),
        tool_system=None,
        mode=mode,
    )
    agent.tool_system = None  # replaced per-test
    return agent


@pytest.fixture(autouse=True)
def _no_state_files(tmp_path):
    pass


class TestModeEscalation:
    @pytest.mark.asyncio
    async def test_approval_switches_mode_and_reexecutes(self):
        calls: list[tuple[AgentMode, str, str, Optional[str]]] = []

        async def handler(from_mode, to_mode, tool_name, reason):
            calls.append((from_mode, to_mode, tool_name, reason))
            return AgentMode.WRITE_TEST

        ts = FakeToolSystem([
            _mode_blocked_result(),
            ToolExecutionResult(tool_name="write_file", success=True,
                                output="written"),
        ])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = handler

        ok, output, error = await agent._execute_tool_call(
            "write_file", {"filepath": "x.txt", "content": "hi"}
        )

        assert ok is True
        assert output == "written"
        assert error is None
        # Handler was asked once, with the right transition.
        assert len(calls) == 1
        assert calls[0][0] == AgentMode.EXPLORE
        assert calls[0][1] == "write_test"
        assert calls[0][2] == "write_file"
        assert "read-only" in calls[0][3]
        # Agent's mode changed and the retry carried the new mode.
        assert agent.mode == AgentMode.WRITE_TEST
        assert ts.calls[1]["mode"] == AgentMode.WRITE_TEST

    @pytest.mark.asyncio
    async def test_denial_keeps_mode_and_returns_block_reason(self):
        async def handler(from_mode, to_mode, tool_name, reason):
            return None  # denied / timeout

        ts = FakeToolSystem([_mode_blocked_result()])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = handler

        ok, output, error = await agent._execute_tool_call(
            "write_file", {"filepath": "x.txt", "content": "hi"}
        )

        assert ok is False
        assert output is None
        assert "read-only" in error
        assert agent.mode == AgentMode.EXPLORE
        assert len(ts.calls) == 1  # no retry

    @pytest.mark.asyncio
    async def test_one_ask_per_transition_per_run(self):
        asks: list[tuple[str, str]] = []

        async def handler(from_mode, to_mode, tool_name, reason):
            asks.append((from_mode.value, to_mode))
            return None  # deny every time

        # Three blocked calls in a row — the handler may be invoked once.
        ts = FakeToolSystem([
            _mode_blocked_result(),
            _mode_blocked_result(),
            _mode_blocked_result(),
        ])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = handler

        for _ in range(3):
            await agent._execute_tool_call(
                "write_file", {"filepath": "x.txt", "content": "hi"}
            )

        assert asks == [("explore", "write_test")]

    @pytest.mark.asyncio
    async def test_no_handler_no_escalation(self):
        ts = FakeToolSystem([_mode_blocked_result()])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = None

        ok, _output, error = await agent._execute_tool_call(
            "write_file", {"filepath": "x.txt", "content": "hi"}
        )
        assert ok is False
        assert "read-only" in error
        assert len(ts.calls) == 1

    @pytest.mark.asyncio
    async def test_success_result_never_asks(self):
        asks: list = []

        async def handler(from_mode, to_mode, tool_name, reason):
            asks.append((from_mode, to_mode))

        ts = FakeToolSystem([
            ToolExecutionResult(tool_name="read_file", success=True,
                                output="data"),
        ])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = handler

        ok, output, error = await agent._execute_tool_call(
            "read_file", {"filepath": "note.txt"}
        )
        assert ok is True
        assert output == "data"
        assert error is None
        assert asks == []

    @pytest.mark.asyncio
    async def test_escalation_marks_system_stale(self):
        async def handler(from_mode, to_mode, tool_name, reason):
            return AgentMode.WRITE_TEST

        ts = FakeToolSystem([
            _mode_blocked_result(),
            ToolExecutionResult(tool_name="write_file", success=True,
                                output="ok"),
        ])
        agent = _make_agent(AgentMode.EXPLORE)
        agent.tool_system = ts
        agent.mode_escalation_handler = handler

        await agent._execute_tool_call(
            "write_file", {"filepath": "x.txt", "content": "hi"}
        )
        # The next _think must rebuild the system prompt (new mode addendum).
        assert agent._system_stale is True
