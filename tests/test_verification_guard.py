"""
WRITE_TEST verification guard + memory admission wiring — Test Suite

Covers:
  - Verification guard (ReAct + Reflective): in WRITE_TEST mode a run that
    wrote something may not close with FINAL_ANSWER until a verifier-class
    tool (run_tests, run_python_script, validate_python_syntax,
    validate_code_quality, validate_runtime) has succeeded. The premature
    answer is rejected as an OBSERVING nudge step; rejections are capped
    at _MAX_VERIFICATION_NUDGES (=2), after which the answer is accepted.
  - BLOCKED escape: declining completion because verification is
    impossible passes through without consuming nudges.
  - Guard is inert in WRITE_NO_TEST / EXPLORE modes and in WRITE_TEST
    runs with no writes.
  - Memory admission (BaseAgent._finalize_run_memory): episodes backed by
    at least one successful tool observation are stored "committed";
    pure-prose runs are stored "candidate".

All tests run OFFLINE — the model is a FakeAdapter with canned responses
and tool execution is stubbed at BaseAgent._execute_tool_call.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_verification_guard.py -v
"""

from __future__ import annotations

from typing import Any, Optional

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.modes import AgentMode
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.core.config import ProviderConfig
from model_harness.memory import ADMISSION_CANDIDATE, ADMISSION_COMMITTED


# ================================================================
# Fixtures / stubs (test_blocked_state.py conventions)
# ================================================================


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class StubHarness:
    def __init__(self, model_id: str = "test-model", memory: Any = None) -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry = {model_id: _provider(model_id)}
        self.memory_systems = memory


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


class FakeMemory:
    """MemorySystems-facade-shaped fake recording store() calls."""

    def __init__(self) -> None:
        self.stored: list[dict] = []

    async def retrieve(self, query: str = "", top_k: int = 5, **kwargs):
        return []

    async def store(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
        admission: str = ADMISSION_COMMITTED,
    ) -> str:
        self.stored.append({
            "content": content,
            "importance": importance,
            "agent_id": agent_id,
            "metadata": metadata or {},
            "admission": admission,
        })
        return f"mem-{len(self.stored)}"


def _tool_call(name: str, arguments: Optional[dict] = None) -> dict:
    """Scripted chat response carrying one tool call."""
    return {
        "content": f"Calling {name}.",
        "tool_calls": [{"name": name, "arguments": arguments or {}}],
    }


_WRITE = _tool_call("write_file", {"filepath": "x.py", "content": "print(1)"})
_RUN_TESTS = _tool_call("run_tests", {"path": "."})
_REFLECT_CONTINUE = (
    '{"assessment": "success", "reasoning": "step done",'
    ' "next_action": "continue"}'
)


def _react(responses, **kwargs):
    agent = ReActAgent(StubHarness(), None, model_id="test-model", **kwargs)
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    _stub_tools(agent)
    return agent, fake


def _reflective(responses, **kwargs):
    agent = ReflectiveAgent(StubHarness(), None, model_id="test-model", **kwargs)
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    _stub_tools(agent)
    return agent, fake


def _stub_tools(agent) -> None:
    """Every tool call succeeds; the guard only inspects step.action/error."""
    async def _exec(tool_name: str, arguments: dict):
        return True, f"{tool_name} ok", None

    agent._execute_tool_call = _exec


async def _run(agent, goal):
    steps = []
    async for step in agent.run(goal):
        steps.append(step)
    return steps


def _nudge_steps(agent) -> list:
    """Run steps carrying a verification-guard rejection observation."""
    return [
        s for s in agent.state.steps
        if s.observation and "verifier tool" in s.observation
    ]


# ================================================================
# ReAct — verification guard
# ================================================================


class TestReactVerificationGuard:
    async def test_rejected_until_verifier_runs(self):
        agent, _ = _react([
            _WRITE,
            "FINAL_ANSWER: created x.py",          # rejected: no verifier yet
            _RUN_TESTS,
            "FINAL_ANSWER: created and verified x.py",
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.status == AgentStatus.COMPLETED
        assert agent.state.stop_reason == "completed"
        nudges = _nudge_steps(agent)
        assert len(nudges) == 1
        assert nudges[0].status == AgentStatus.OBSERVING
        assert "run_tests" in nudges[0].observation
        assert agent.state.context["verification_nudges"] == 1
        assert agent.state.get_final_output() == "created and verified x.py"

    async def test_accepted_after_nudge_cap(self):
        agent, _ = _react([
            _WRITE,
            "FINAL_ANSWER: done",   # nudge 1
            "FINAL_ANSWER: done",   # nudge 2 (cap)
            "FINAL_ANSWER: done",   # accepted past the cap
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "completed"
        assert len(_nudge_steps(agent)) == 2
        assert agent.state.context["verification_nudges"] == 2
        assert agent.state.get_final_output() == "done"

    async def test_blocked_escape_not_nudged(self):
        agent, _ = _react([
            _WRITE,
            "BLOCKED: no test suite exists — Verified: file written; "
            "Not verified: behavior",
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert _nudge_steps(agent) == []
        assert "verification_nudges" not in agent.state.context

    async def test_write_no_test_mode_inert(self):
        agent, _ = _react(
            [_WRITE, "FINAL_ANSWER: done"],
            mode=AgentMode.WRITE_NO_TEST,
        )
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "completed"
        assert _nudge_steps(agent) == []
        assert "verification_nudges" not in agent.state.context

    async def test_explore_mode_inert(self):
        agent, _ = _react(
            [_WRITE, "FINAL_ANSWER: done"],
            mode=AgentMode.EXPLORE,
        )
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "completed"
        assert _nudge_steps(agent) == []

    async def test_write_test_without_writes_accepted(self):
        agent, _ = _react(["FINAL_ANSWER: just an answer"])
        await _run(agent, "Say hi")

        assert agent.state.stop_reason == "completed"
        assert _nudge_steps(agent) == []
        assert "verification_nudges" not in agent.state.context


# ================================================================
# Reflective — verification guard
# ================================================================


class TestReflectiveVerificationGuard:
    async def test_rejected_until_verifier_runs(self):
        agent, _ = _reflective([
            _WRITE,
            _REFLECT_CONTINUE,
            "FINAL_ANSWER: created x.py",          # rejected: no verifier yet
            _RUN_TESTS,
            _REFLECT_CONTINUE,
            "FINAL_ANSWER: created and verified x.py",
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.status == AgentStatus.COMPLETED
        assert agent.state.stop_reason == "completed"
        nudges = _nudge_steps(agent)
        assert len(nudges) == 1
        assert nudges[0].status == AgentStatus.OBSERVING
        assert "run_tests" in nudges[0].observation
        assert agent.state.context["verification_nudges"] == 1

    async def test_accepted_after_nudge_cap(self):
        agent, _ = _reflective([
            _WRITE,
            _REFLECT_CONTINUE,
            "FINAL_ANSWER: done",   # nudge 1
            "FINAL_ANSWER: done",   # nudge 2 (cap)
            "FINAL_ANSWER: done",   # accepted past the cap
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "completed"
        assert len(_nudge_steps(agent)) == 2
        assert agent.state.context["verification_nudges"] == 2

    async def test_blocked_escape_not_nudged(self):
        agent, _ = _reflective([
            _WRITE,
            _REFLECT_CONTINUE,
            "BLOCKED: no test suite exists — Verified: file written; "
            "Not verified: behavior",
        ])
        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert _nudge_steps(agent) == []
        assert "verification_nudges" not in agent.state.context


# ================================================================
# Memory admission wiring (_finalize_run_memory)
# ================================================================


class TestEpisodeAdmission:
    async def test_tool_backed_episode_committed(self):
        memory = FakeMemory()
        agent = ReActAgent(
            StubHarness(memory=memory), None, model_id="test-model"
        )
        fake = FakeAdapter([_WRITE, _RUN_TESTS, "FINAL_ANSWER: done"])
        agent._get_adapter = lambda model_id: fake
        _stub_tools(agent)

        await _run(agent, "Create x.py with a hello script")

        assert agent.state.stop_reason == "completed"
        assert len(memory.stored) == 1
        assert memory.stored[0]["admission"] == ADMISSION_COMMITTED
        assert (
            agent.state.context["memory_episode"]["admission"]
            == ADMISSION_COMMITTED
        )

    async def test_pure_prose_episode_candidate(self):
        memory = FakeMemory()
        agent = ReActAgent(
            StubHarness(memory=memory), None, model_id="test-model"
        )
        fake = FakeAdapter(["FINAL_ANSWER: pure prose answer"])
        agent._get_adapter = lambda model_id: fake
        _stub_tools(agent)

        await _run(agent, "Say hi")

        assert agent.state.stop_reason == "completed"
        assert len(memory.stored) == 1
        assert memory.stored[0]["admission"] == ADMISSION_CANDIDATE
        assert (
            agent.state.context["memory_episode"]["admission"]
            == ADMISSION_CANDIDATE
        )
