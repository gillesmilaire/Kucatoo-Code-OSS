"""
ReAct termination fixes — Test Suite

Covers the two termination gaps fixed in model_harness/agents/react.py:

  1. No-tool-call = final answer: a response with no tool call terminates
     the run with that content as the result, even without the
     ``FINAL_ANSWER:`` prefix (the prefix path is unchanged).
  2. Repeat-call nudge: an exact duplicate tool call (same tool, same
     arguments) is not executed twice; the agent receives a synthetic
     observation pointing at the earlier result. Calls with different
     arguments still execute.

All tests run OFFLINE using mock adapters and mock tool systems
(same infrastructure style as tests/test_phase3.py).

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_react_termination.py -v
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig


# ================================================================
# Mock Infrastructure (mirrors tests/test_phase3.py style)
# ================================================================


class MockToolResult:
    """Simulates ToolExecutionResult from Phase 2."""

    def __init__(
        self,
        success: bool = True,
        output: Any = None,
        error: Optional[str] = None,
    ):
        self.success = success
        self.output = output
        self.error = error


class MockChatAdapter:
    """Pre-programmed adapter that returns canned responses in order."""

    def __init__(self, responses: list[dict] | None = None):
        self._responses: list[dict] = list(responses or [])
        self._idx = 0
        self.call_count = 0

    async def chat_complete(
        self,
        messages: list[dict] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.call_count += 1
        if self._idx < len(self._responses):
            resp = self._responses[self._idx]
            self._idx += 1
            return resp
        return {
            "content": "",
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
            },
        }

    async def close(self) -> None:
        pass


class MockToolSystem:
    """Mock tool system; counts executions per tool name."""

    def __init__(self) -> None:
        self._tools: dict[str, dict] = {}
        self.exec_counts: dict[str, int] = {}

    def add_tool(self, name: str, func: Any, description: str = "") -> None:
        self._tools[name] = {
            "func": func,
            "openai_format": {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        }

    def get_openai_tools(self, tags: list[str] | None = None) -> list[dict]:
        return [t["openai_format"] for t in self._tools.values()]

    async def execute_tool(self, name: str, **kwargs: Any) -> MockToolResult:
        self.exec_counts[name] = self.exec_counts.get(name, 0) + 1
        if name not in self._tools:
            return MockToolResult(success=False, error=f"Tool '{name}' not found")
        try:
            output = self._tools[name]["func"](**kwargs)
            return MockToolResult(success=True, output=output)
        except Exception as e:
            return MockToolResult(success=False, error=str(e))


class MockHarness:
    """Mock harness for agent testing without real API calls."""

    def __init__(self, model_id: str = "test-model") -> None:
        self.model_id = model_id
        self.config = MagicMock()
        self.config.default_model = model_id
        self.registry = MagicMock()
        self.registry._data: dict[str, ProviderConfig] = {}
        self.registry.get = lambda mid: self.registry._data.get(mid)
        self.provider_mesh = MagicMock()
        self.provider_mesh._adapters: dict[str, Any] = {}
        self.tool_system = None

    def register_model(self, model_id: str) -> ProviderConfig:
        config = ProviderConfig(
            model_id=model_id,
            provider="test",
            api_base="https://test.example.com/v1",
            api_key_env="TEST_API_KEY",
            api_key="test-key",
            temperature=0.2,
            cost_per_1k_input=0.001,
            cost_per_1k_output=0.002,
        )
        self.registry._data[model_id] = config
        return config

    def set_adapter(self, model_id: str, adapter: MockChatAdapter) -> None:
        self.provider_mesh._adapters[model_id] = adapter


def _make_tool_call(name: str, arguments: dict, call_id: str = "call_1") -> dict:
    """Build an OpenAI-format tool call dict."""
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _make_response(content: str = "", tool_calls: list[dict] | None = None) -> dict:
    """Build a mock chat_complete response dict."""
    return {
        "content": content,
        "tool_calls": tool_calls or [],
        "token_usage": {
            "prompt_tokens": 50,
            "completion_tokens": 30,
            "total_tokens": 80,
        },
    }


def _collect_steps(coro_factory):
    """Run an async agent and collect all yielded steps."""
    loop = asyncio.new_event_loop()

    async def _run():
        steps = []
        async for step in coro_factory():
            steps.append(step)
        return steps

    try:
        result = loop.run_until_complete(_run())
    finally:
        loop.close()
    return result


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture
def harness() -> MockHarness:
    h = MockHarness(model_id="test-model")
    h.register_model("test-model")
    return h


@pytest.fixture
def tool_system() -> MockToolSystem:
    ts = MockToolSystem()
    ts.add_tool(
        name="read_file",
        func=lambda path: f"contents of {path}",
        description="Read a file",
    )
    return ts


# ================================================================
# 1. No-tool-call = final answer
# ================================================================


class TestNoToolCallTerminates:
    """A response with no tool call is the final answer, prefix or not."""

    def test_plain_answer_without_prefix_terminates(self, harness, tool_system):
        """Model answers directly (no tool call, no FINAL_ANSWER: prefix):
        the run completes with that text as the result."""
        adapter = MockChatAdapter([
            _make_response(content="The answer is 42."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("What is the answer?"))

        final = steps[-1]
        assert final.status == AgentStatus.COMPLETED
        assert final.output == "The answer is 42."
        assert agent.state.status == AgentStatus.COMPLETED
        # Terminated on the first model call — no nudge loop.
        assert adapter.call_count == 1

    def test_final_answer_prefix_still_works(self, harness, tool_system):
        """The documented FINAL_ANSWER: path is unchanged."""
        adapter = MockChatAdapter([
            _make_response(
                content="Thinking out loud.\nFINAL_ANSWER: The pie uses four berries."
            ),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Name the fruits."))

        final = steps[-1]
        assert final.status == AgentStatus.COMPLETED
        # Only the part after the prefix is the output.
        assert final.output == "The pie uses four berries."
        assert adapter.call_count == 1


# ================================================================
# 2. Repeat-call nudge
# ================================================================


class TestRepeatCallNudge:
    """Exact duplicate tool calls are nudged, not re-executed."""

    def test_exact_duplicate_not_executed_twice(self, harness, tool_system):
        """read_file(same path) twice in a row: the tool runs once, the
        second step gets the synthetic nudge observation, and the agent
        can then terminate with a plain answer."""
        adapter = MockChatAdapter([
            _make_response(
                content="Let me read the file.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(
                content="Let me read it again.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(content="The file says: contents of a.txt"),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read a.txt and summarize."))

        # The tool executed exactly once.
        assert tool_system.exec_counts["read_file"] == 1
        # The duplicate step carries the nudge observation. (The run
        # yields the same AgentStep object several times as its status
        # changes, so assert on state.steps — one entry per step.)
        nudge_step = agent.state.steps[2]
        assert nudge_step.action == "read_file"
        assert "already called 'read_file'" in nudge_step.observation
        assert "contents of a.txt" in nudge_step.observation  # earlier result
        assert nudge_step.error is None
        # The run terminates with the plain-text final answer.
        assert steps[-1].status == AgentStatus.COMPLETED
        assert steps[-1].output == "The file says: contents of a.txt"

    def test_same_tool_different_args_still_executes(self, harness, tool_system):
        """Same tool with DIFFERENT arguments is not a duplicate."""
        adapter = MockChatAdapter([
            _make_response(
                content="Read the first file.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(
                content="Read the second file.",
                tool_calls=[_make_tool_call("read_file", {"path": "b.txt"})],
            ),
            _make_response(content="Read both files."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read a.txt and b.txt."))

        assert tool_system.exec_counts["read_file"] == 2
        assert agent.state.steps[1].observation == '"contents of a.txt"'
        assert agent.state.steps[2].observation == '"contents of b.txt"'
        assert steps[-1].status == AgentStatus.COMPLETED


# ================================================================
# 3. Leaked-markup recovery
# ================================================================


# DeepSeek-style DSML tool call leaked into the content field (the model
# wrote the call as text instead of emitting a native tool_call).
_DSML_LEAK = (
    "<\uFF5CDSML\uFF5Ctool_calls>\n"
    "<\uFF5CDSML\uFF5Cinvoke name=\"read_file\">\n"
    "<\uFF5CDSML\uFF5Cparameter name=\"path\" string=\"true\">a.txt"
    "</\uFF5CDSML\uFF5Cparameter>\n"
    "</\uFF5CDSML\uFF5Cinvoke>\n"
    "</\uFF5CDSML\uFF5Ctool_calls>"
)


class TestLeakedMarkupNudge:
    """A tool call leaked as text/markup is nudged, not treated as the
    final answer; genuine prose that merely mentions tool calls is not."""

    def test_leaked_dsml_is_nudged_then_recovers(self, harness, tool_system):
        """Model emits a DSML tool call as content (no native tool_call):
        the agent nudges it to re-issue, the proper call then executes,
        and the run completes — instead of terminating on garbage."""
        adapter = MockChatAdapter([
            _make_response(content=_DSML_LEAK),          # leaked → nudge
            _make_response(                              # re-issued properly
                content="Reading the file.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(content="The file says: contents of a.txt"),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read a.txt and summarize."))

        # The leaked step was nudged, not terminated.
        nudge_step = agent.state.steps[1]
        assert nudge_step.status == AgentStatus.OBSERVING
        assert "proper tool-calling format" in nudge_step.observation
        # The re-issued call actually executed.
        assert tool_system.exec_counts["read_file"] == 1
        # The run completed with a clean final answer.
        assert steps[-1].status == AgentStatus.COMPLETED
        assert steps[-1].output == "The file says: contents of a.txt"

    def test_prose_mentioning_tool_calls_not_flagged(self, harness, tool_system):
        """A genuine final answer that contains the words 'tool_calls'
        (but no markup) terminates normally — no false-positive nudge."""
        answer = "Note: the model emitted tool_calls as plain text earlier."
        adapter = MockChatAdapter([_make_response(content=answer)])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Explain what happened."))

        assert steps[-1].status == AgentStatus.COMPLETED
        assert steps[-1].output == answer
        assert adapter.call_count == 1  # terminated immediately, no nudge

    def test_persistent_leak_terminates_with_stripped_output(self, harness, tool_system):
        """If the model keeps leaking markup past the nudge cap, the run
        still terminates (no infinite loop) with the markup stripped."""
        adapter = MockChatAdapter([
            _make_response(content=_DSML_LEAK),   # nudge 1
            _make_response(content=_DSML_LEAK),   # nudge 2
            _make_response(content=_DSML_LEAK),   # cap hit → terminate
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read a.txt."))

        assert steps[-1].status == AgentStatus.COMPLETED
        # The raw DSML tags are stripped from the final output.
        assert "<\uFF5CDSML\uFF5C" not in steps[-1].output

    def test_bare_pipe_markup_is_flagged_and_stripped(self, harness, tool_system):
        """Fix 8: the bare pipe-form leak (<｜tool_calls｜> without the DSML
        prefix) is detected by the nudge path and fully removed by the
        stripper (only inline content survives)."""
        leak = (
            "<\uFF5Ctool_calls\uFF5C>\n"
            "<\uFF5Cinvoke name=\"read_file\"\uFF5C>\n"
            "<\uFF5Cparameter name=\"filepath\"\uFF5C>hello.py"
            "</\uFF5Cparameter\uFF5C>\n"
            "</\uFF5Cinvoke\uFF5C>\n"
            "</\uFF5Ctool_calls\uFF5C>"
        )
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)
        assert agent._looks_like_leaked_markup(leak)
        cleaned = agent._strip_leaked_markup(leak)
        assert "\uFF5C" not in cleaned
        assert "hello.py" in cleaned  # inline content survives (best-effort)


# ================================================================
# 4. File-action guard + repeat-call cache invalidation
# ================================================================


class TestWriteGuardAndCacheInvalidation:
    """Editing tools (replace_in_file etc.) count as a "save" for the
    file-action guard, and a successful file mutation invalidates cached
    repeat-call results so a re-read returns fresh content."""

    def _add_replace_tool(self, tool_system: MockToolSystem) -> None:
        tool_system.add_tool(
            name="replace_in_file",
            func=lambda filepath, old, new: f"replaced in {filepath}",
            description="Replace text in a file",
        )

    def test_replace_in_file_counts_as_save(self, harness, tool_system):
        """A file goal completed via replace_in_file must NOT trigger the
        'you have NOT actually called write_file' rejection — the edit is
        a real save."""
        self._add_replace_tool(tool_system)
        adapter = MockChatAdapter([
            _make_response(
                content="Editing the file.",
                tool_calls=[_make_tool_call(
                    "replace_in_file",
                    {"filepath": "PRD.md", "old": "1.0", "new": "1.1"},
                )],
            ),
            _make_response(content="FINAL_ANSWER: PRD.md updated to v1.1."),
            # The WRITE_TEST verification guard rejects the answer twice
            # (no verifier-class tool ran after the edit); the third
            # FINAL_ANSWER is accepted past the nudge cap. The write-guard
            # assertion below is unaffected — the rejection text differs.
            _make_response(content="FINAL_ANSWER: PRD.md updated to v1.1."),
            _make_response(content="FINAL_ANSWER: PRD.md updated to v1.1."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(
            lambda: agent.run("Save the version bump to the PRD.md file.")
        )

        assert steps[-1].status == AgentStatus.COMPLETED
        assert steps[-1].output == "PRD.md updated to v1.1."
        # No step should carry the guard's rejection observation.
        assert not any(
            "NOT actually called" in (s.observation or "")
            for s in agent.state.steps
        )

    def test_read_after_write_re_executes(self, harness, tool_system):
        """read_file → replace_in_file → read_file(same path): the second
        read must actually execute (the cached first-read result is stale
        after the write), not be answered with the repeat-call nudge."""
        self._add_replace_tool(tool_system)
        adapter = MockChatAdapter([
            _make_response(
                content="Read it first.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(
                content="Now edit it.",
                tool_calls=[_make_tool_call(
                    "replace_in_file",
                    {"filepath": "a.txt", "old": "x", "new": "y"},
                )],
            ),
            _make_response(
                content="Re-read to verify.",
                tool_calls=[_make_tool_call("read_file", {"path": "a.txt"})],
            ),
            _make_response(content="Verified the edit."),
        ])
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read a.txt, then edit it."))

        # The second read executed instead of hitting the stale cache.
        assert tool_system.exec_counts["read_file"] == 2
        assert not any(
            "already called 'read_file'" in (s.observation or "")
            for s in agent.state.steps
        )
        assert steps[-1].status == AgentStatus.COMPLETED
