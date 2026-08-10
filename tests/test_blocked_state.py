"""
BLOCKED terminal state — stopping discipline.

The agent may decline to claim completion (verification impossible or
objective underspecified) via a line-start "BLOCKED:" (ReAct) or a
reflection next_action of "blocked" (Reflective). Both end the run with
stop_reason="blocked" — a legitimate outcome, not a failure, and NOT
overridden by the file-action write guard.
"""

from __future__ import annotations

from typing import Any, Optional

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.core.config import ProviderConfig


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


def _react(responses):
    agent = ReActAgent(StubHarness(), None, model_id="test-model")
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    return agent, fake


def _reflective(responses):
    agent = ReflectiveAgent(StubHarness(), None, model_id="test-model")
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    return agent, fake


async def _run(agent, goal):
    steps = []
    async for step in agent.run(goal):
        steps.append(step)
    return steps


class TestReactBlocked:
    async def test_blocked_prefix_terminates_with_reason(self):
        agent, _ = _react([
            "BLOCKED: no test suite exists — Verified: pages read; "
            "Not verified: code correctness",
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")

    async def test_blocked_not_overridden_by_file_guard(self):
        # A file-creation goal without a write would normally trigger the
        # guard — but declining completion because the write can't be
        # verified is legitimate and must pass through.
        agent, _ = _react([
            "BLOCKED: cannot verify the deliverable — the PDF is "
            "password-protected, so a faithful summary cannot be written",
        ])
        steps = await _run(agent, "Write summary.md of the report")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "password-protected" in (steps[-1].output or "")

    async def test_final_answer_unaffected(self):
        agent, _ = _react(["FINAL_ANSWER: all good"])
        await _run(agent, "Say hi")
        assert agent.state.stop_reason == "completed"


class TestReflectiveBlocked:
    async def test_blocked_reflection_terminates_with_reason(self):
        agent, _ = _reflective([
            # Step 1: a real tool call (reflection only runs after an action).
            {"content": "Let me check for tests.",
             "tool_calls": [{"name": "list_files",
                             "arguments": {"pattern": "*tests*"}}]},
            # Step 2: the reflection declares blocked.
            '{"assessment": "failure", "reasoning": "no verifier available",'
            ' "next_action": "blocked",'
            ' "revised_approach": "Verified: file read. Not verified: '
            'behavior, because no tests exist."}',
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")

    async def test_blocked_prefix_without_tool_call(self):
        agent, _ = _reflective([
            "BLOCKED: no test suite exists — Verified: pages read; "
            "Not verified: code correctness",
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")
