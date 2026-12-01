"""Phase 0 tool allowlist enforcement at exposure and execution."""

from __future__ import annotations

import json

import pytest

from model_harness.agents.dtos import AgentConfig
from model_harness.agents.framework import AgentFramework
from model_harness.agents.react import ReActAgent
from model_harness.agents.registry import AgentRegistry
from model_harness.tools.system import ToolSystem


class StubHarness:
    def __init__(self):
        self.config = type("Config", (), {"default_model": "test-model"})()
        self.registry = {}
        self.memory_systems = None


def _system(calls):
    system = ToolSystem(register_builtins=False)

    def alpha(value: str = "a") -> str:
        calls.append(("alpha", value))
        return value

    def beta(value: str = "b") -> str:
        calls.append(("beta", value))
        return value

    system.registry.register(alpha)
    system.registry.register(beta, requires_confirmation=True)
    return system


def _names(schemas):
    return [schema["function"]["name"] for schema in schemas]


def test_none_empty_and_subset_schema_semantics():
    system = _system([])
    unrestricted = ReActAgent(StubHarness(), system, tools=None)
    empty = ReActAgent(StubHarness(), system, tools=[])
    subset = ReActAgent(StubHarness(), system, tools=["alpha"])

    assert _names(unrestricted._get_available_tools()) == ["alpha", "beta"]
    assert empty._get_available_tools() == []
    assert empty._get_tool_descriptions() == "(no tools available)"
    assert _names(subset._get_available_tools()) == ["alpha"]
    assert "alpha" in subset._get_tool_descriptions()
    assert "beta" not in subset._get_tool_descriptions()


def test_explicit_empty_allowlist_also_hides_ask_user():
    system = _system([])

    async def question_handler(question, choices, multi):
        return None

    legacy = ReActAgent(StubHarness(), system, tools=None)
    legacy.question_handler = question_handler
    empty = ReActAgent(StubHarness(), system, tools=[])
    empty.question_handler = question_handler
    assert "ask_user" in _names(legacy._get_available_tools())
    assert empty._get_available_tools() == []


@pytest.mark.asyncio
async def test_agent_execution_enforces_allowlist_even_with_auto_confirm():
    calls = []
    system = _system(calls)
    subset = ReActAgent(
        StubHarness(), system, tools=["alpha"], auto_confirm_tools=True
    )
    empty = ReActAgent(
        StubHarness(), system, tools=[], auto_confirm_tools=True
    )
    allowed = await subset._execute_tool_call("alpha", {"value": "ok"})
    denied = await subset._execute_tool_call("beta", {"value": "no"})
    empty_denied = await empty._execute_tool_call("alpha", {"value": "no"})
    assert allowed == (True, "ok", None)
    assert denied[0] is False and "not allowed" in denied[2]
    assert empty_denied[0] is False and "not allowed" in empty_denied[2]
    assert calls == [("alpha", "ok")]


@pytest.mark.asyncio
async def test_confirmed_retry_rechecks_allowlist_and_exact_tool():
    calls = []
    system = _system(calls)
    agent = ReActAgent(StubHarness(), system, tools=["beta"])

    async def confirmation(tool_name, arguments):
        agent.allowed_tools = frozenset()
        return True

    agent.confirmation_handler = confirmation
    success, _, error = await agent._execute_tool_call("beta", {"value": "no"})
    assert success is False
    assert "not allowed" in error
    assert calls == []


@pytest.mark.asyncio
async def test_legitimate_confirmed_retry_still_executes():
    calls = []
    system = _system(calls)
    agent = ReActAgent(StubHarness(), system, tools=["beta"])

    async def confirmation(tool_name, arguments):
        return True

    agent.confirmation_handler = confirmation
    assert await agent._execute_tool_call("beta", {"value": "yes"}) == (
        True, "yes", None
    )
    assert calls == [("beta", "yes")]


def test_agent_config_and_per_run_tools_propagate_through_registries():
    system = _system([])
    registry = AgentRegistry()
    registry.register(
        "react", ReActAgent,
        AgentConfig(agent_type="react", model_id="test-model", tools=["alpha"]),
    )
    configured = registry.create("react", StubHarness(), system)
    overridden = registry.create("react", StubHarness(), system, tools=[])
    assert configured.allowed_tools == frozenset({"alpha"})
    assert overridden.allowed_tools == frozenset()

    framework = AgentFramework(StubHarness(), system)
    framework._configs["react"] = AgentConfig(
        agent_type="react", model_id="test-model", tools=["beta"]
    )
    assert framework.create_agent("react").allowed_tools == frozenset({"beta"})
    assert framework.create_agent("react", tools=[]).allowed_tools == frozenset()
    assert AgentConfig(tools=[]).to_dict()["tools"] == []


@pytest.mark.asyncio
async def test_tool_system_schema_and_execution_alternate_path():
    calls = []
    system = _system(calls)
    assert _names(system.get_openai_tools(allowed_tools=[])) == []
    assert _names(system.get_openai_tools(allowed_tools=["alpha"])) == ["alpha"]
    denied = await system.execute_tool("beta", value="no", allowed_tools=[])
    allowed = await system.execute_tool("alpha", value="ok", allowed_tools=["alpha"])
    assert denied.success is False and "not allowed" in denied.error
    assert allowed.success is True
    assert calls == [("alpha", "ok")]


@pytest.mark.asyncio
async def test_tool_call_handler_alternate_path_denies_disallowed_call():
    calls = []
    system = _system(calls)
    tool_calls = [{
        "id": "call-1",
        "type": "function",
        "function": {"name": "beta", "arguments": json.dumps({"value": "no"})},
    }]
    conversation = await system.handle_tool_calls(tool_calls, [], allowed_tools=[])
    payload = json.loads(conversation[-1]["content"])
    assert payload["success"] is False
    assert "not allowed" in payload["error"]
    assert calls == []
