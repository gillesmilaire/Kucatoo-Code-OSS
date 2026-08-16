"""
Tool-schema caching (§3.4 benchmark follow-up) — Test Suite.

The asyncio capacity probe found per-run setup (~70ms) dominated by
rebuilding ~52 OpenAI tool schemas + the description block per agent
run. The registry now caches both, version-keyed; any registration
invalidates.

Covers:
  - openai_tools: identical content across calls, shallow copy per
    caller (append-safe), invalidation on register
  - descriptions: byte-identical format to the legacy per-run
    formatting, invalidation on register
  - BaseAgent._get_tool_descriptions: serves from the cache, appends
    ask_user exactly when a question handler is installed
  - cache actually prevents rebuilds (to_openai_tool call count)

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_tool_schema_cache.py -v
"""

from __future__ import annotations

from pathlib import Path

import pytest

from model_harness.agents.react import ReActAgent
from model_harness.tools.registry import ToolRegistry
from tests.test_agent_memory import StubHarness


def _probe(registry: ToolRegistry) -> None:
    def zzz_probe(x: str = "") -> str:
        """A probe tool."""
        return x

    registry.register(fn=zzz_probe, name="zzz_probe", read_only=True)


class TestOpenAiToolsCache:
    def test_identical_content_and_copy_semantics(self):
        reg = ToolRegistry()
        _probe(reg)
        a = reg.openai_tools()
        b = reg.openai_tools()
        assert a == b
        assert a is not b  # shallow copy — callers may append
        a.append({"injected": True})
        assert "injected" not in [t.get("function", {}).get("name")
                                  for t in reg.openai_tools()]

    def test_registration_invalidates(self):
        reg = ToolRegistry()
        before = [t["function"]["name"] for t in reg.openai_tools()]
        _probe(reg)
        after = [t["function"]["name"] for t in reg.openai_tools()]
        assert "zzz_probe" not in before and "zzz_probe" in after

    def test_no_rebuild_when_cached(self):
        """to_openai_tool is invoked once per tool, not per call."""
        reg = ToolRegistry()
        _probe(reg)
        calls = {"n": 0}
        from model_harness.tools.dtos import ToolSpec

        original = ToolSpec.to_openai_tool

        def counting(self):
            calls["n"] += 1
            return original(self)

        ToolSpec.to_openai_tool = counting
        try:
            reg.openai_tools()
            first = calls["n"]
            assert first > 0
            reg.openai_tools()
            reg.openai_tools()
            assert calls["n"] == first  # served from cache
        finally:
            ToolSpec.to_openai_tool = original


class TestDescriptionsCache:
    def test_format_matches_legacy(self):
        reg = ToolRegistry()
        _probe(reg)
        cached = reg.descriptions()
        legacy = "\n".join(
            f"  - {name}: {reg.get(name).spec.description}"
            for name in reg._tools
        )
        assert cached == legacy

    def test_registration_invalidates(self):
        reg = ToolRegistry()
        assert "zzz_probe" not in reg.descriptions()
        _probe(reg)
        assert "zzz_probe" in reg.descriptions()


class TestBaseAgentDescriptions:
    def _agent(self, registry) -> ReActAgent:
        harness = StubHarness()

        class _TS:
            pass

        ts = _TS()
        ts.registry = registry
        return ReActAgent(harness=harness, tool_system=ts,
                          model_id="test-model")

    def test_serves_from_registry_cache(self):
        reg = ToolRegistry()
        _probe(reg)
        agent = self._agent(reg)
        assert agent._get_tool_descriptions() == reg.descriptions()

    def test_ask_user_appended_only_with_handler(self):
        reg = ToolRegistry()
        _probe(reg)
        agent = self._agent(reg)
        without = agent._get_tool_descriptions()
        assert "ask_user" not in without

        async def handler(question, choices, multi):
            return None

        agent.question_handler = handler
        with_handler = agent._get_tool_descriptions()
        assert "ask_user" in with_handler
        # The registry block is a prefix; exactly one line was added.
        assert with_handler.count("\n") == without.count("\n") + 1

    def test_no_tool_system_fallbacks(self):
        agent = ReActAgent(harness=StubHarness(), model_id="m")
        assert agent._get_tool_descriptions() == "(no tools available)"


class TestCacheAwareCost:
    def test_cached_tokens_bill_at_ratio(self):
        from model_harness.mesh.cost_tracker import CostTracker

        t = CostTracker()
        t.record_usage(
            model_id="deepseek-v4-flash",
            prompt_tokens=1000, completion_tokens=1000,
            cost_per_1k_input=0.002, cost_per_1k_output=0.006,
            cached_tokens=800, cache_price_ratio=0.1,
        )
        expected = round((200 + 800 * 0.1) / 1000 * 0.002 + 0.006, 6)
        assert abs(t._records[-1].cost - expected) < 1e-9

    def test_legacy_ratio_one_unchanged(self):
        from model_harness.mesh.cost_tracker import CostTracker

        t = CostTracker()
        t.record_usage(
            model_id="x", prompt_tokens=1000, completion_tokens=0,
            cost_per_1k_input=0.002,
        )
        assert abs(t._records[-1].cost - 0.002) < 1e-9

    def test_base_estimate_cost_cache_aware(self):
        from model_harness.agents.base import BaseAgent
        from tests.test_phase3 import MockHarness, ProviderConfig

        h = MockHarness("ds")
        h.register_model("ds", ProviderConfig(
            model_id="ds", provider="deepseek",
            cache_price_ratio=0.1,
            cost_per_1k_input=0.002, cost_per_1k_output=0.006,
        ))
        from model_harness.agents.react import ReActAgent

        agent = ReActAgent(harness=h, model_id="ds")
        cost = agent._estimate_cost(
            {"prompt_tokens": 1000, "completion_tokens": 1000,
             "cached_tokens": 800}, "ds"
        )
        assert abs(cost - round((200 + 80) / 1000 * 0.002 + 0.006, 6)) < 1e-9
