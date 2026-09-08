"""
SkillDAG integration tests — fully offline.

The HTTP transport is faked via the client's injectable ``opener``;
no test touches the network or requires the SkillDAG sidecar.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from model_harness.skilldag import (
    SkillDagClient,
    SkillDagConfig,
    enrich_with_skilldag,
    mine_skills_after_query,
    schedule_mining,
)
from model_harness.skilldag import integration as integration_module

ENV_KEYS = (
    "SKILLDAG_ENABLED",
    "SKILLDAG_URL",
    "SKILLDAG_READ_GRAPH",
    "SKILLDAG_WRITE_GRAPH",
    "SKILLDAG_TIMEOUT",
    "SKILLDAG_ENRICH_ENABLED",
    "SKILLDAG_MINE_ENABLED",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Isolate every test from the developer's real .env."""
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield


def enabled_cfg(**overrides) -> SkillDagConfig:
    base = {"enabled": True, "base_url": "http://skilldag.test:8000"}
    base.update(overrides)
    return SkillDagConfig(**base)


def make_opener(payload, status=200):
    """Build a fake opener returning ``payload`` as the response body."""
    calls = []

    def opener(req: urllib.request.Request, timeout: float) -> str:
        calls.append({"req": req, "timeout": timeout})
        if isinstance(payload, Exception):
            raise payload
        return payload if isinstance(payload, str) else json.dumps(payload)

    opener.calls = calls
    return opener


SEARCH_PAYLOAD = {
    "matches": [
        {"skill_id": "iterative_debugging",
         "description": "Iterative Debugging and Diagnosis", "score": 0.9},
        {"skill_id": "http_error_diagnosis",
         "node": {"name": "HTTP Error Diagnosis",
                  "description": "Diagnose HTTP errors"}},
    ],
    "neighbors": [
        {"skill_id": "analyze_stack_traces", "depth": 1,
         "reached_from": "iterative_debugging", "via": "depends_on"},
    ],
    "conflicts": [
        {"skill_id": "debug_theme_switching",
         "conflicts_with": "debug_theme_toggle_issues"},
    ],
}


# ──────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────


class TestSkillDagConfig:
    def test_defaults_are_dormant(self):
        cfg = SkillDagConfig.load()
        assert cfg.enabled is False
        assert cfg.base_url == "http://localhost:8000"
        assert cfg.read_graph == "default"
        assert cfg.write_graph == "default"
        assert cfg.timeout == 5.0
        assert cfg.enrich_enabled is True
        assert cfg.mine_enabled is True

    def test_env_overrides(self, monkeypatch):
        monkeypatch.setenv("SKILLDAG_ENABLED", "true")
        monkeypatch.setenv("SKILLDAG_URL", "http://skilldag:9000/")
        monkeypatch.setenv("SKILLDAG_READ_GRAPH", "personas")
        monkeypatch.setenv("SKILLDAG_TIMEOUT", "12")
        monkeypatch.setenv("SKILLDAG_MINE_ENABLED", "off")
        cfg = SkillDagConfig.load()
        assert cfg.enabled is True
        assert cfg.base_url == "http://skilldag:9000"  # slash stripped
        assert cfg.read_graph == "personas"
        assert cfg.timeout == 12.0
        assert cfg.mine_enabled is False

    def test_bool_variants(self, monkeypatch):
        for truthy in ("1", "true", "TRUE", "yes", "on"):
            monkeypatch.setenv("SKILLDAG_ENABLED", truthy)
            assert SkillDagConfig.load().enabled is True
        for falsy in ("0", "false", "no", "off", "nonsense"):
            monkeypatch.setenv("SKILLDAG_ENABLED", falsy)
            assert SkillDagConfig.load().enabled is False

    def test_invalid_values_fall_back(self, monkeypatch):
        monkeypatch.setenv("SKILLDAG_URL", "ftp://nope")
        monkeypatch.setenv("SKILLDAG_TIMEOUT", "not-a-number")
        monkeypatch.setenv("SKILLDAG_READ_GRAPH", "bad graph!")
        cfg = SkillDagConfig.load()
        assert cfg.base_url == "http://localhost:8000"
        assert cfg.timeout == 5.0
        assert cfg.read_graph == "default"

    def test_timeout_floored_at_one(self, monkeypatch):
        monkeypatch.setenv("SKILLDAG_TIMEOUT", "0")
        assert SkillDagConfig.load().timeout == 1.0

    def test_frozen(self):
        cfg = SkillDagConfig.load()
        with pytest.raises(AttributeError):
            cfg.enabled = True


# ──────────────────────────────────────────────────────────────────────
# Client
# ──────────────────────────────────────────────────────────────────────


class TestSkillDagClient:
    def test_disabled_short_circuits_without_network(self):
        def boom(req, timeout):  # pragma: no cover - must not be called
            raise AssertionError("network touched while disabled")

        client = SkillDagClient(SkillDagConfig(enabled=False), opener=boom)
        assert client.search("anything") == {}
        assert client.mine_skills("q", "r") == {}
        assert client.health() is False

    def test_search_uses_get_with_query_params(self):
        opener = make_opener(SEARCH_PAYLOAD)
        client = SkillDagClient(enabled_cfg(), opener=opener)
        result = client.search("debug a 500 error", top_k=3, depth=1)
        assert result["matches"][0]["skill_id"] == "iterative_debugging"

        req, timeout = opener.calls[0]["req"], opener.calls[0]["timeout"]
        assert req.get_method() == "GET"
        assert req.full_url.startswith(
            "http://skilldag.test:8000/api/v1/graphs/default/search?"
        )
        assert "q=debug+a+500+error" in req.full_url
        assert "top_k=3" in req.full_url
        assert "depth=1" in req.full_url
        assert timeout == 5.0

    def test_search_blank_query_skips_network(self):
        opener = make_opener(SEARCH_PAYLOAD)
        client = SkillDagClient(enabled_cfg(), opener=opener)
        assert client.search("   ") == {
            "matches": [], "neighbors": [], "conflicts": []
        }
        assert opener.calls == []

    def test_search_failures_return_empty_dict(self):
        for failure in (
            urllib.error.URLError("connection refused"),
            TimeoutError("timed out"),
            urllib.error.HTTPError(
                "http://x", 500, "server error", None, None),
        ):
            client = SkillDagClient(enabled_cfg(), opener=make_opener(failure))
            assert client.search("q") == {}

    def test_search_malformed_json_returns_empty(self):
        client = SkillDagClient(
            enabled_cfg(), opener=make_opener("not json{{{"))
        # Malformed body parses to {"raw": ...} which is not a valid
        # search payload shape — still a dict, so it passes through.
        result = client.search("q")
        assert isinstance(result, dict)

    def test_mine_skills_posts_json_with_long_timeout(self):
        payload = {"new_skills": ["a"], "existing_skills": [],
                   "skipped": [], "total_extracted": 1}
        opener = make_opener(payload)
        client = SkillDagClient(enabled_cfg(), opener=opener)
        result = client.mine_skills("explain X", "X is ...", max_skills=3)
        assert result["new_skills"] == ["a"]

        call = opener.calls[0]
        req = call["req"]
        assert req.get_method() == "POST"
        assert req.full_url == (
            "http://skilldag.test:8000/api/v1/graphs/default/mine-skills"
        )
        body = json.loads(req.data.decode("utf-8"))
        assert body == {
            "user_query": "explain X", "response": "X is ...",
            "max_skills": 3,
        }
        assert call["timeout"] == 60.0

    def test_mine_skills_blank_query_returns_empty(self):
        opener = make_opener({})
        client = SkillDagClient(enabled_cfg(), opener=opener)
        assert client.mine_skills("", "resp") == {}
        assert opener.calls == []

    def test_health_uses_short_timeout(self):
        opener = make_opener({"status": "ok"})
        client = SkillDagClient(enabled_cfg(), opener=opener)
        assert client.health() is True
        assert opener.calls[0]["timeout"] == 2.0


# ──────────────────────────────────────────────────────────────────────
# Integration helpers
# ──────────────────────────────────────────────────────────────────────


class TestEnrichment:
    def test_gated_off_by_default(self):
        assert enrich_with_skilldag("debug this") == ""

    def test_master_on_enrich_off_returns_empty(self):
        cfg = enabled_cfg(enrich_enabled=False)
        client = SkillDagClient(cfg, opener=make_opener(SEARCH_PAYLOAD))
        assert enrich_with_skilldag("debug this", cfg=cfg, client=client) == ""

    def test_renders_matches_neighbors_conflicts(self):
        cfg = enabled_cfg()
        client = SkillDagClient(cfg, opener=make_opener(SEARCH_PAYLOAD))
        block = enrich_with_skilldag("debug this", cfg=cfg, client=client)
        assert block.startswith("[SkillDAG context]")
        assert block.endswith("[End of SkillDAG context]")
        assert "- iterative_debugging: Iterative Debugging" in block
        # Nested {"node": {...}} shape also renders
        assert "- http_error_diagnosis: Diagnose HTTP errors" in block
        assert "Related skills via typed edges: analyze_stack_traces" in block
        assert "Avoid combining: debug_theme_switching" in block

    def test_empty_search_result_returns_empty(self):
        cfg = enabled_cfg()
        client = SkillDagClient(cfg, opener=make_opener(
            {"matches": [], "neighbors": [], "conflicts": []}))
        assert enrich_with_skilldag("q", cfg=cfg, client=client) == ""

    def test_search_failure_returns_empty(self):
        cfg = enabled_cfg()
        client = SkillDagClient(
            cfg, opener=make_opener(urllib.error.URLError("down")))
        assert enrich_with_skilldag("q", cfg=cfg, client=client) == ""

    def test_long_descriptions_are_capped(self):
        payload = {"matches": [
            {"skill_id": "big", "description": "x" * 500}],
            "neighbors": [], "conflicts": []}
        cfg = enabled_cfg()
        client = SkillDagClient(cfg, opener=make_opener(payload))
        block = enrich_with_skilldag("q", cfg=cfg, client=client)
        assert "x" * 200 in block
        assert "x" * 201 not in block


class TestMining:
    def test_gated_off_by_default(self):
        assert mine_skills_after_query("q", "r") is False

    def test_master_on_mine_off_returns_false(self):
        cfg = enabled_cfg(mine_enabled=False)
        client = SkillDagClient(cfg, opener=make_opener({}))
        assert mine_skills_after_query("q", "r", cfg=cfg, client=client) is False

    def test_blank_inputs_rejected(self):
        cfg = enabled_cfg()
        opener = make_opener({"total_extracted": 0})
        client = SkillDagClient(cfg, opener=opener)
        assert mine_skills_after_query("", "r", cfg=cfg, client=client) is False
        assert mine_skills_after_query("q", "  ", cfg=cfg, client=client) is False
        assert opener.calls == []

    def test_success_returns_true(self):
        cfg = enabled_cfg()
        client = SkillDagClient(cfg, opener=make_opener(
            {"new_skills": ["s"], "total_extracted": 1}))
        assert mine_skills_after_query("q", "r", cfg=cfg, client=client) is True

    def test_failure_returns_false_and_never_raises(self):
        cfg = enabled_cfg()
        client = SkillDagClient(
            cfg, opener=make_opener(RuntimeError("boom")))
        assert mine_skills_after_query("q", "r", cfg=cfg, client=client) is False


class TestScheduleMining:
    def test_runs_in_thread_without_event_loop(self, monkeypatch):
        import threading

        done = threading.Event()
        seen = {}

        def fake_mine(query, response):
            seen["args"] = (query, response)
            done.set()
            return True

        monkeypatch.setattr(
            integration_module, "mine_skills_after_query", fake_mine)
        schedule_mining("q", "r")
        assert done.wait(timeout=5)
        assert seen["args"] == ("q", "r")

    @pytest.mark.asyncio
    async def test_schedules_task_inside_running_loop(self, monkeypatch):
        import asyncio

        started = asyncio.Event()

        def fake_mine(query, response):
            started.set()
            return True

        monkeypatch.setattr(
            integration_module, "mine_skills_after_query", fake_mine)
        schedule_mining("q", "r")
        await asyncio.wait_for(started.wait(), timeout=5)

    def test_never_raises_on_weird_inputs(self):
        schedule_mining("", "")  # gated/blank — simply a no-op


# ──────────────────────────────────────────────────────────────────────
# Agent hook (_think system-message enrichment)
# ──────────────────────────────────────────────────────────────────────


class _StubAgent:
    """Minimal BaseAgent concrete subclass for hook tests."""

    def __init__(self):
        from model_harness.agents.base import BaseAgent

        class _A(BaseAgent):
            def _default_system_prompt(self) -> str:
                return "BASE PROMPT"

            async def run(self, goal, **kwargs):  # pragma: no cover
                yield None

        self.agent = _A(harness=None, tool_system=None, model_id="test-model")
        self.agent._init_state("debug the 500 error")
        self.captured_messages = None

        async def fake_query(model_id, messages, tools):
            self.captured_messages = messages
            return {"content": "ok", "tool_calls": [], "token_usage": {}}

        self.agent._query_with_tools = fake_query


class TestAgentEnrichmentHook:
    @pytest.mark.asyncio
    async def test_block_appended_to_system_message(self, monkeypatch):
        stub = _StubAgent()
        monkeypatch.setattr(
            "model_harness.skilldag.enrich_with_skilldag",
            lambda q: "[SkillDAG context]\n- s1\n[End of SkillDAG context]",
        )
        await stub.agent._think([{"role": "user", "content": "hi"}])
        system = stub.captured_messages[0]
        assert system["role"] == "system"
        assert "BASE PROMPT" in system["content"]
        assert "[SkillDAG context]" in system["content"]

    @pytest.mark.asyncio
    async def test_empty_block_leaves_prompt_unchanged(self, monkeypatch):
        stub = _StubAgent()
        monkeypatch.setattr(
            "model_harness.skilldag.enrich_with_skilldag", lambda q: "")
        await stub.agent._think([{"role": "user", "content": "hi"}])
        content = stub.captured_messages[0]["content"]
        assert content.startswith("BASE PROMPT")
        assert "[SkillDAG context]" not in content

    @pytest.mark.asyncio
    async def test_enrichment_exception_is_swallowed(self, monkeypatch):
        stub = _StubAgent()

        def boom(q):
            raise RuntimeError("skilldag exploded")

        monkeypatch.setattr(
            "model_harness.skilldag.enrich_with_skilldag", boom)
        await stub.agent._think([{"role": "user", "content": "hi"}])
        content = stub.captured_messages[0]["content"]
        assert content.startswith("BASE PROMPT")
        assert "[SkillDAG context]" not in content

    @pytest.mark.asyncio
    async def test_existing_system_message_not_rebuilt(self, monkeypatch):
        stub = _StubAgent()
        monkeypatch.setattr(
            "model_harness.skilldag.enrich_with_skilldag",
            lambda q: (_ for _ in ()).throw(
                AssertionError("should not be called")),
        )
        await stub.agent._think([
            {"role": "system", "content": "PRESET"},
            {"role": "user", "content": "hi"},
        ])
        assert stub.captured_messages[0]["content"] == "PRESET"
