"""
MissionContract (light) + per-workspace dead-end log.

MissionContract: every run gets a deterministic contract (intent /
objective / constraints / verification criteria / open questions) built
from the goal and the active mode policy, injected into the system prompt
and persisted in run state.

Dead ends: runs that end without success (status FAILED, or stop_reason
blocked/failed/max_steps) are appended to <workspace>/.kucatoo_deadends.jsonl;
runs with a similar goal get a bounded "Known dead ends" block injected
once per run. All log I/O is fail-open.

Fixture pattern follows tests/test_blocked_state.py (StubHarness /
FakeAdapter); workspace pinning follows tests/test_files_routes.py
(ported_common.set_workspace_root with restore).
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from model_harness.agents import deadends
from model_harness.agents.dtos import AgentState, AgentStatus, MissionContract
from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig
from model_harness.tools.ported import common as ported_common


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class StubHarness:
    def __init__(self, model_id: str = "test-model") -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry = {model_id: _provider(model_id)}
        self.memory_systems = None


class FakeAdapter:
    """Offline adapter: pops scripted responses (test_compaction.py style)."""

    def __init__(self, responses: Optional[list[Any]] = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append(messages or [])
        if self._responses:
            scripted = self._responses.pop(0)
            if isinstance(scripted, dict):
                scripted.setdefault(
                    "token_usage",
                    {"prompt_tokens": 10, "completion_tokens": 5,
                     "total_tokens": 15},
                )
                return scripted
            content = scripted
        else:
            content = "FINAL_ANSWER: done"
        return {
            "content": content,
            "tool_calls": [],
            "token_usage": {"prompt_tokens": 10, "completion_tokens": 5,
                            "total_tokens": 15},
        }


def _react(responses, **kwargs):
    agent = ReActAgent(StubHarness(), None, model_id="test-model", **kwargs)
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    return agent, fake


async def _run(agent, goal):
    steps = []
    async for step in agent.run(goal):
        steps.append(step)
    return steps


@pytest.fixture
def workspace(tmp_path):
    """Pin the workspace root to a tmp dir; restore the previous root."""
    prev_root = ported_common.WORKSPACE_ROOT
    ws = tmp_path / "ws"
    ws.mkdir()
    ported_common.set_workspace_root(ws)
    yield ws
    ported_common.set_workspace_root(prev_root)


def _system_messages(fake) -> list[str]:
    """All system-message contents the adapter was called with."""
    return [
        m["content"]
        for call in fake.calls
        for m in call
        if m.get("role") == "system"
    ]


class TestMissionContract:
    async def test_populated_write_test_mode(self):
        agent, _ = _react(["FINAL_ANSWER: done"], mode="write_test")
        await _run(agent, "Fix the parser bug")
        mission = agent.state.mission
        assert isinstance(mission, MissionContract)
        assert mission.intent == "Fix the parser bug"
        assert mission.objective == "Fix the parser bug"
        assert mission.open_questions == []
        assert any(
            "verification tool" in c for c in mission.verification_criteria
        )

    async def test_populated_explore_mode(self):
        agent, _ = _react(["FINAL_ANSWER: done"], mode="explore")
        await _run(agent, "Review the auth module")
        mission = agent.state.mission
        assert isinstance(mission, MissionContract)
        assert any(
            "file:line" in c for c in mission.verification_criteria
        )
        # Read-only policy data surfaces as a constraint.
        assert any("read-only" in c for c in mission.constraints)
        assert any("docs/explore" in c for c in mission.constraints)

    async def test_write_no_test_mode_criteria(self):
        agent, _ = _react(["FINAL_ANSWER: done"], mode="write_no_test")
        await _run(agent, "Write a script")
        assert any(
            "write guard" in c
            for c in agent.state.mission.verification_criteria
        )

    async def test_injected_into_system_prompt(self):
        agent, fake = _react(["FINAL_ANSWER: done"])
        await _run(agent, "Explain the routing table")
        systems = _system_messages(fake)
        assert systems, "adapter never saw a system message"
        content = systems[0]
        assert "=== Mission contract ===" in content
        assert "Objective: Explain the routing table" in content
        assert "Verification:" in content
        assert "Open questions (pre-registered): none" in content
        assert "Clarification policy" in content

    async def test_state_dict_round_trip(self):
        agent, _ = _react(["FINAL_ANSWER: done"], mode="explore")
        await _run(agent, "Survey the tests")
        restored = AgentState.from_dict(agent.state.to_dict())
        assert restored.mission is not None
        assert restored.mission.to_dict() == agent.state.mission.to_dict()
        # JSON round-trip too (the trace persists via to_json).
        restored_json = AgentState.from_json(agent.state.to_json())
        assert restored_json.mission.objective == "Survey the tests"
        assert restored_json.mission.verification_criteria == [
            "findings cite file:line evidence"
        ]

    def test_mission_absent_round_trip(self):
        # States built outside a run have no contract; it must survive
        # serialization as None.
        state = AgentState(goal="g")
        restored = AgentState.from_dict(state.to_dict())
        assert restored.mission is None


class TestDeadEndRecording:
    async def test_blocked_run_recorded(self, workspace):
        agent, _ = _react(["BLOCKED: cannot verify without a test suite"])
        await _run(agent, "Verify the checksum module")
        assert agent.state.stop_reason == "blocked"

        log = workspace / deadends.LOG_FILENAME
        assert log.is_file()
        records = deadends.load_dead_ends()
        assert len(records) == 1
        rec = records[0]
        assert rec["verdict"] == "blocked"
        assert "Verify the checksum module" in rec["goal_excerpt"]
        assert len(rec["goal_hash"]) == 12
        assert rec["approach"]
        assert agent.state.context.get("dead_end_recorded") is True

    async def test_max_steps_run_recorded(self, workspace):
        tool_call = {
            "content": "Listing files.",
            "tool_calls": [{"name": "list_files",
                            "arguments": {"pattern": "*"}}],
        }
        agent, _ = _react([tool_call, tool_call], max_steps=1)
        await _run(agent, "Catalog every file in the repo")
        assert agent.state.stop_reason == "max_steps"
        assert agent.state.status == AgentStatus.FAILED

        records = deadends.load_dead_ends()
        assert len(records) == 1
        assert records[0]["verdict"] == "max_steps"

    async def test_successful_run_not_recorded(self, workspace):
        agent, _ = _react(["FINAL_ANSWER: all good"])
        await _run(agent, "Say hi")
        assert agent.state.stop_reason == "completed"
        assert not (workspace / deadends.LOG_FILENAME).exists()
        assert "dead_end_recorded" not in agent.state.context

    async def test_fail_open_when_workspace_unwritable(self, tmp_path):
        # Point the workspace root at a path that cannot be a directory
        # (a regular file): every log I/O fails and must not raise.
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        prev_root = ported_common.WORKSPACE_ROOT
        ported_common.set_workspace_root(blocker / "sub")
        try:
            agent, _ = _react(["BLOCKED: cannot verify"])
            await _run(agent, "Check the thing")  # must not raise
            assert agent.state.stop_reason == "blocked"
            assert "dead_end_recorded" not in agent.state.context
        finally:
            ported_common.set_workspace_root(prev_root)


class TestDeadEndRetrieval:
    def test_similar_goal_retrieves(self, tmp_path):
        deadends.record_dead_end(
            goal="build a flask website with login page",
            approach="Agent episode: wrote templates but no routes",
            verdict="failed",
            workspace_root=tmp_path,
        )
        hits = deadends.find_relevant_deadends(
            "create flask website for authentication page",
            workspace_root=tmp_path,
        )
        assert len(hits) == 1
        assert "login page" in hits[0]["goal_excerpt"]

    def test_dissimilar_goal_not_retrieved(self, tmp_path):
        deadends.record_dead_end(
            goal="build a flask website with login page",
            approach="Agent episode: wrote templates",
            verdict="failed",
            workspace_root=tmp_path,
        )
        hits = deadends.find_relevant_deadends(
            "analyze the database migration schema",
            workspace_root=tmp_path,
        )
        assert hits == []

    def test_missing_log_returns_empty(self, tmp_path):
        assert deadends.find_relevant_deadends("anything",
                                               workspace_root=tmp_path) == []

    async def test_injected_once_per_run_on_similar_goal(self, workspace):
        # Run 1: a blocked run seeds the dead-end log.
        agent1, _ = _react([
            "BLOCKED: wrote templates but routing was never verified"
        ])
        await _run(agent1, "build a flask website with login page")
        assert agent1.state.context.get("dead_end_recorded") is True

        # Run 2: a similar goal recalls the dead end into the system prompt.
        agent2, fake2 = _react(["FINAL_ANSWER: done"])
        await _run(agent2, "create flask website for authentication page")
        systems = _system_messages(fake2)
        matches = [c for c in systems if "Known dead ends" in c]
        assert len(matches) == 1  # injected exactly once
        assert "[blocked]" in matches[0]
        assert "login page" in matches[0]
        assert agent2.state.context.get("dead_ends_cited") == 1
        assert agent2.state.context.get("dead_end_recall") is True

        # The context gate prevents re-injection when a later _think call
        # rebuilds the system message in the same run.
        await agent2._think([{"role": "user", "content": "again"}])
        last_systems = _system_messages(fake2)
        assert sum("Known dead ends" in c for c in last_systems) == 1

    async def test_not_injected_for_dissimilar_goal(self, workspace):
        agent1, _ = _react(["BLOCKED: no verifier"])
        await _run(agent1, "build a flask website with login page")

        agent2, fake2 = _react(["FINAL_ANSWER: done"])
        await _run(agent2, "analyze the database migration schema")
        assert all(
            "Known dead ends" not in c for c in _system_messages(fake2)
        )
        assert "dead_ends_cited" not in agent2.state.context


class TestDeadEndCap:
    def test_log_trimmed_to_max_records(self, tmp_path):
        for i in range(deadends.MAX_RECORDS + 5):
            deadends.record_dead_end(
                goal=f"unique task number {i} xyzzy",
                approach=f"approach {i}",
                verdict="failed",
                workspace_root=tmp_path,
            )
        records = deadends.load_dead_ends(workspace_root=tmp_path)
        assert len(records) == deadends.MAX_RECORDS
        # Newest records are kept.
        assert f"number {deadends.MAX_RECORDS + 4}" in records[-1]["goal_excerpt"]
        assert "number 0 " not in records[0]["goal_excerpt"]


class TestNoExplicitWorkspace:
    def test_recording_skipped_on_cwd_fallback(self, tmp_path, monkeypatch):
        """With no scoped/pinned workspace, nothing is written into the
        bare cwd fallback (regression: test-suite agent runs leaked
        .kucatoo_deadends.jsonl into the repo root)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(ported_common, "WORKSPACE_ROOT", None)
        rec = deadends.record_dead_end(
            goal="some failing task",
            approach="tried X",
            verdict="failed",
        )
        assert rec is None
        assert not (tmp_path / deadends.LOG_FILENAME).exists()
