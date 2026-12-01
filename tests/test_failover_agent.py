"""Agent-path cross-provider failover.

Agent mode does not call ``ProviderMesh.query`` — ``_query_with_tools`` fetches
the adapter from the mesh's private cache and calls the provider directly. A
failover implemented only in the mesh would therefore pass every mesh test and
do nothing at all for the mode customers actually run. These tests exercise the
agent path specifically.

The rule that matters: a substitute receives the SAME structured request —
messages, tools, tool_choice. ``_query_fallback`` (tool-less, flattened to
text) is a last resort, not the failover.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any, Optional

import pytest

ROOT = sys.path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from model_harness.agents.react import ReActAgent  # noqa: E402
from model_harness.core.config import ProviderConfig  # noqa: E402


class _Err(Exception):
    def __init__(self, status: int, message: str = "provider error"):
        super().__init__(message)
        self.status_code = status


class APITimeoutError(Exception):
    pass


class _Adapter:
    """Records the exact call, then fails or answers."""

    def __init__(self, *, status: int | None = None, content: str = "done",
                 error: Exception | None = None):
        self.status = status
        self.content = content
        self.error = error
        self.calls: list[dict] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append({"messages": messages, "kwargs": kwargs})
        if self.error is not None:
            raise self.error
        if self.status is not None:
            raise _Err(self.status)
        return {"content": self.content, "tool_calls": [],
                "token_usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def _cfg(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        api_base="https://test.example.com/v1",
        api_key_env="TEST_KEY",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
        supports_tools=True,
        temperature=0.2,
    )


def _agent(adapters: dict[str, _Adapter], model_id: str = "primary"):
    registry = {mid: _cfg(mid) for mid in adapters}
    harness = SimpleNamespace(
        config=SimpleNamespace(default_model=model_id),
        registry=registry,
        provider_mesh=SimpleNamespace(
            _adapters=adapters,
            health_checker=SimpleNamespace(
                failures=[], record_failure=lambda m: None),
        ),
    )
    return ReActAgent(harness, tool_system=None, model_id=model_id,
                      max_steps=1)


TOOLS = [{"type": "function",
          "function": {"name": "read_file", "description": "read",
                       "parameters": {"type": "object", "properties": {}}}}]


class TestAgentFailover:
    @pytest.mark.asyncio
    async def test_it_continues_on_a_substitute_when_the_primary_is_down(self):
        primary = _Adapter(status=503)
        backup = _Adapter(content="served by the substitute")
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        result = await agent._query_with_tools("primary",
                                              [{"role": "user", "content": "hi"}],
                                              TOOLS)
        assert result["content"] == "served by the substitute"
        assert len(primary.calls) == 1
        assert backup.calls, "the substitute must actually be called"

    @pytest.mark.asyncio
    async def test_a_timeout_continues_on_a_substitute(self):
        primary = _Adapter(error=APITimeoutError("provider read timed out"))
        backup = _Adapter(content="served after timeout")
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        result = await agent._query_with_tools(
            "primary", [{"role": "user", "content": "hi"}], TOOLS)

        assert result["content"] == "served after timeout"
        assert len(primary.calls) == 1
        assert len(backup.calls) == 1

    @pytest.mark.asyncio
    async def test_the_substitute_receives_the_same_structured_request(self):
        """Tools and message structure survive the switch. Losing them turns an
        agent into a narrator — the exact defect the tool-less fallback was
        always a compromise about."""
        primary = _Adapter(status=503)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]
        messages = [{"role": "system", "content": "sys"},
                    {"role": "user", "content": "hi"}]

        await agent._query_with_tools("primary", messages, TOOLS)

        kwargs = backup.calls[0]["kwargs"]
        assert kwargs.get("tools") == TOOLS
        assert kwargs.get("tool_choice") == "auto"
        assert backup.calls[0]["messages"] == messages

    @pytest.mark.asyncio
    async def test_structured_agent_calls_use_extended_read_timeout(self):
        primary = _Adapter()
        agent = _agent({"primary": primary})
        agent._failover_chain = lambda model_id, requires_tools=False: [model_id]

        await agent._query_with_tools(
            "primary", [{"role": "user", "content": "hi"}], TOOLS)

        assert primary.calls[0]["kwargs"]["timeout"] == 180.0

    @pytest.mark.asyncio
    async def test_the_temperature_comes_from_the_model_being_called(self):
        primary = _Adapter(status=503)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent.harness.registry["backup"].temperature = 0.9
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        await agent._query_with_tools("primary",
                                      [{"role": "user", "content": "hi"}], TOOLS)
        assert backup.calls[0]["kwargs"]["temperature"] == 0.9

    @pytest.mark.asyncio
    async def test_a_broken_credential_does_not_fail_over(self):
        """Our key is wrong; a substitute refuses identically, and moving on
        would hide the broken key from whoever has to fix it."""
        primary = _Adapter(status=401)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        with pytest.raises(_Err):
            await agent._query_with_tools(
                "primary", [{"role": "user", "content": "hi"}], TOOLS)
        assert backup.calls == []

    @pytest.mark.asyncio
    async def test_the_substitution_is_recorded_for_the_stream(self):
        from model_harness.core import activity

        primary = _Adapter(status=503)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        seen = []
        token = activity.set_sink(seen.append)
        try:
            await agent._query_with_tools(
                "primary", [{"role": "user", "content": "hi"}], TOOLS)
        finally:
            activity.reset_sink(token)
        assert agent.last_failover is not None
        assert agent.last_failover["from"] == "primary"
        assert agent.last_failover["to"] == "backup"
        assert agent.last_failover["reason"]
        retry = next(e for e in seen if e["event"] == "llm_retry")
        assert retry["data"]["model"] == "backup"
        assert retry["data"]["failed_model"] == "primary"

    @pytest.mark.asyncio
    async def test_the_serving_model_follows_the_substitute(self):
        """Cost attribution reads serving_model. Charging a run at the requested
        model's rates when a substitute did the work under-reports the spend —
        and a subscriber's tier cap is enforced against that number."""
        primary = _Adapter(status=503)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        await agent._query_with_tools("primary",
                                      [{"role": "user", "content": "hi"}], TOOLS)
        assert agent.serving_model == "backup"

    @pytest.mark.asyncio
    async def test_the_serving_model_is_unset_when_nothing_failed(self):
        agent = _agent({"primary": _Adapter()})
        agent._failover_chain = lambda model_id, requires_tools=False: [model_id]
        await agent._query_with_tools("primary",
                                      [{"role": "user", "content": "hi"}], TOOLS)
        assert agent.serving_model is None, (
            "attribution falls back to the requested model; inventing a "
            "serving_model would be a second source of truth")

    @pytest.mark.asyncio
    async def test_no_record_when_the_primary_serves(self):
        agent = _agent({"primary": _Adapter()})
        agent._failover_chain = lambda model_id, requires_tools=False: [model_id]
        await agent._query_with_tools("primary",
                                      [{"role": "user", "content": "hi"}], TOOLS)
        assert agent.last_failover is None

    @pytest.mark.asyncio
    async def test_agent_failures_reach_the_circuit_breaker(self):
        """Agent traffic never passes through the mesh, so only this hook can
        teach the breaker that a provider is down."""
        recorded: list[str] = []
        primary = _Adapter(status=503)
        backup = _Adapter()
        agent = _agent({"primary": primary, "backup": backup})
        agent.harness.provider_mesh.health_checker = SimpleNamespace(
            record_failure=lambda m: recorded.append(m))
        agent._failover_chain = lambda model_id, requires_tools=False: [
            model_id, "backup"]

        await agent._query_with_tools("primary",
                                      [{"role": "user", "content": "hi"}], TOOLS)
        assert recorded == ["primary"]

    @pytest.mark.asyncio
    async def test_an_empty_chain_is_just_the_model(self):
        """Fail-open: without a chain the agent behaves exactly as it did
        before this feature existed."""
        agent = _agent({"primary": _Adapter()})
        # No monkeypatching: the real resolver runs. The test registry holds no
        # substitute table entries, so the chain collapses to the model itself.
        chain = agent._failover_chain("primary", requires_tools=True)
        assert chain[0] == "primary"
        assert all(isinstance(m, str) for m in chain)
