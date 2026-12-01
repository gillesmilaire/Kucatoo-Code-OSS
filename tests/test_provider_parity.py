"""
Provider parity tests — capabilities ported from Kucatoo's llms/ modules.

Covers:
  - ProviderConfig: api_key_env_fallback resolution order, top_p pin,
    static extra_body, preset values (MOONSHOT/ZAI fallbacks, Kimi top_p,
    MiniMax reasoning_split + GroupId header)
  - OpenAIAdapter: top_p passthrough, config extra_body merged with the
    thinking toggle, GroupId header resolution, reasoning_content captured
    (Kimi/DeepSeek reasoning_content; MiniMax reasoning_details text join)
  - Prompt-cache observability: supports_prompt_cache presets, usage parsing
    of cached_tokens (OpenAI/Moonshot) and prompt_cache_hit/miss_tokens
    (DeepSeek), CostTracker cache-hit-rate summary
  - ReActAgent: reasoning_content replayed on assistant history messages

All tests run OFFLINE with fake clients/stubs. No API keys or network.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_provider_parity.py -v
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Optional

import pytest

from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.core.config import (
    DEEPSEEK_V4_FLASH,
    DEEPSEEK_V4_PRO,
    GLM_52_CODE,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    KIMI_K3,
    MINIMAX_M3,
    QWEN_37_MAX,
    QWEN_38_MAX,
    ModelCapabilities,
    ProviderConfig,
)
from model_harness.mesh.adapter import OpenAIAdapter
from model_harness.mesh.cost_tracker import CostTracker


# ================================================================
# Fakes / stubs
# ================================================================


def _make_stream(text: str = "chunk"):
    chunk = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
    )

    class _Stream:
        def __aiter__(self):
            async def _gen():
                yield chunk

            return _gen()

    return _Stream()


def _make_complete_response(
    message: SimpleNamespace, usage: Optional[SimpleNamespace] = None
) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=usage or SimpleNamespace(prompt_tokens=3, completion_tokens=2),
        model="test-model",
    )


class FakeCompletions:
    """Captures create() kwargs and returns a canned response."""

    def __init__(self, response: Optional[SimpleNamespace] = None) -> None:
        self.calls: list[dict] = []
        self._response = response or _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None)
        )

    async def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return _make_stream()
        return self._response


def _make_adapter(
    cfg: ProviderConfig, response: Optional[SimpleNamespace] = None
) -> tuple[OpenAIAdapter, FakeCompletions]:
    """OpenAIAdapter with a pre-injected fake OpenAI client."""
    adapter = OpenAIAdapter(cfg)
    completions = FakeCompletions(response)
    adapter._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return adapter, completions


def _cfg(**overrides) -> ProviderConfig:
    base = dict(
        model_id="test-model",
        provider="test",
        api_key_env="PARITY_TEST_KEY",
        api_key="test",
    )
    base.update(overrides)
    return ProviderConfig(**base)


# ================================================================
# Config: env fallback / top_p / extra_body
# ================================================================


class TestApiKeyEnvFallback:
    def test_fallback_used_when_primary_missing(self, monkeypatch):
        monkeypatch.delenv("PARITY_PRIMARY", raising=False)
        monkeypatch.setenv("PARITY_FALLBACK", "fallback-key")
        cfg = _cfg(
            api_key="",
            api_key_env="PARITY_PRIMARY",
            api_key_env_fallback="PARITY_FALLBACK",
        )
        assert cfg.get_api_key() == "fallback-key"

    def test_primary_wins_over_fallback(self, monkeypatch):
        monkeypatch.setenv("PARITY_PRIMARY", "primary-key")
        monkeypatch.setenv("PARITY_FALLBACK", "fallback-key")
        cfg = _cfg(
            api_key="",
            api_key_env="PARITY_PRIMARY",
            api_key_env_fallback="PARITY_FALLBACK",
        )
        assert cfg.get_api_key() == "primary-key"

    def test_direct_key_wins_over_env(self, monkeypatch):
        monkeypatch.setenv("PARITY_PRIMARY", "primary-key")
        cfg = _cfg(
            api_key="direct-key",
            api_key_env="PARITY_PRIMARY",
            api_key_env_fallback="PARITY_FALLBACK",
        )
        assert cfg.get_api_key() == "direct-key"

    def test_none_when_nothing_set(self, monkeypatch):
        monkeypatch.delenv("PARITY_PRIMARY", raising=False)
        monkeypatch.delenv("PARITY_FALLBACK", raising=False)
        cfg = _cfg(
            api_key="",
            api_key_env="PARITY_PRIMARY",
            api_key_env_fallback="PARITY_FALLBACK",
        )
        assert cfg.get_api_key() is None
        assert cfg.has_api_key() is False

    def test_kimi_presets_have_moonshot_fallback_and_top_p(self):
        for cfg in (KIMI_K27_CODE, KIMI_K27_HIGHSPEED, KIMI_K3):
            assert cfg.api_key_env_fallback == "MOONSHOT_API_KEY"
            assert cfg.top_p == 0.95

    def test_glm_preset_uses_zai_endpoint_with_fallback(self):
        # GLM is routed through Zhipu's z.ai international coding endpoint
        # with GLM_API_KEY (ZAI_API_KEY is the documented fallback) — moved
        # off the Bailian Coding Plan endpoint whose weekly quota is
        # separate from the user's Zhipu quota.
        assert GLM_52_CODE.api_base == "https://api.z.ai/api/coding/paas/v4"
        assert GLM_52_CODE.api_key_env == "GLM_API_KEY"
        assert GLM_52_CODE.api_key_env_fallback == "ZAI_API_KEY"
        # GLM deliberately has no pinned top_p.
        assert GLM_52_CODE.top_p is None

    def test_minimax_preset_reasoning_split_and_groupid(self):
        assert MINIMAX_M3.extra_body == {"reasoning_split": True}
        assert MINIMAX_M3.extra_headers == {"GroupId": "$MINIMAX_GROUP_ID"}

    def test_defaults_are_empty(self):
        cfg = ProviderConfig(model_id="m", provider="p", api_key="k")
        assert cfg.api_key_env_fallback == ""
        assert cfg.top_p is None
        assert cfg.extra_body == {}

    def test_to_dict_exposes_new_fields(self):
        d = MINIMAX_M3.to_dict()
        assert d["api_key_env_fallback"] == MINIMAX_M3.api_key_env_fallback
        assert d["top_p"] is None
        assert d["extra_body"] == {"reasoning_split": True}


# ================================================================
# Adapter: top_p / extra_body / GroupId header
# ================================================================


class TestAdapterKwargs:
    async def test_top_p_sent_in_chat_complete(self):
        adapter, completions = _make_adapter(_cfg(top_p=0.95))
        await adapter.chat_complete(prompt="hi")
        assert completions.calls[0]["top_p"] == 0.95

    async def test_explicit_timeout_sent_in_chat_complete(self):
        adapter, completions = _make_adapter(_cfg())
        await adapter.chat_complete(prompt="hi", timeout=180.0)
        assert completions.calls[0]["timeout"] == 180.0

    async def test_top_p_sent_in_stream(self):
        adapter, completions = _make_adapter(_cfg(top_p=0.95))
        async for _ in adapter.stream_completion("hi"):
            pass
        assert completions.calls[0]["top_p"] == 0.95

    async def test_top_p_absent_by_default(self):
        adapter, completions = _make_adapter(_cfg())
        await adapter.chat_complete(prompt="hi")
        assert "top_p" not in completions.calls[0]

    async def test_config_extra_body_sent(self):
        adapter, completions = _make_adapter(
            _cfg(extra_body={"reasoning_split": True})
        )
        await adapter.chat_complete(prompt="hi")
        assert completions.calls[0]["extra_body"] == {"reasoning_split": True}

    async def test_config_extra_body_merged_with_thinking(self):
        adapter, completions = _make_adapter(
            _cfg(
                supports_thinking_toggle=True,
                extra_body={"reasoning_split": True},
            )
        )
        await adapter.chat_complete(prompt="hi", thinking=True)
        assert completions.calls[0]["extra_body"] == {
            "reasoning_split": True,
            "thinking": {"type": "enabled"},
        }

    async def test_groupid_header_resolved(self, monkeypatch):
        monkeypatch.setenv("PARITY_GROUP_ID", "gid-123")
        adapter, completions = _make_adapter(
            _cfg(extra_headers={"GroupId": "$PARITY_GROUP_ID"})
        )
        await adapter.chat_complete(prompt="hi")
        assert completions.calls[0]["extra_headers"] == {"GroupId": "gid-123"}


# ================================================================
# Adapter: reasoning_content capture
# ================================================================


class TestReasoningContentCapture:
    async def test_reasoning_content_captured(self):
        response = _make_complete_response(
            SimpleNamespace(
                content="answer",
                tool_calls=None,
                reasoning_content="deep thought",
            )
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.chat_complete(prompt="hi")
        assert result["reasoning_content"] == "deep thought"
        assert result["content"] == "answer"

    async def test_minimax_reasoning_details_joined(self):
        response = _make_complete_response(
            SimpleNamespace(
                content="answer",
                tool_calls=None,
                reasoning_content=None,
                reasoning_details=[
                    {"type": "reasoning.text", "text": "part one. "},
                    {"type": "reasoning.text", "text": "part two."},
                ],
            )
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.chat_complete(prompt="hi")
        assert result["reasoning_content"] == "part one. part two."

    async def test_reasoning_content_none_by_default(self):
        adapter, _ = _make_adapter(_cfg())
        result = await adapter.chat_complete(prompt="hi")
        assert result["reasoning_content"] is None


# ================================================================
# Agent: reasoning_content replayed in history
# ================================================================


class StubReasoningAdapter:
    """First call: tool call + reasoning_content. Second: FINAL_ANSWER."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def chat_complete(
        self, messages: Optional[list[dict]] = None, **kwargs: Any
    ) -> dict:
        self.calls.append({"messages": messages, "kwargs": kwargs})
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if len(self.calls) == 1:
            return {
                "content": "I should look around first.",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": "{}"},
                    }
                ],
                "reasoning_content": "deep thought",
                "encrypted_content": "opaque-ciphertext",
                "token_usage": usage,
            }
        return {
            "content": "FINAL_ANSWER: done",
            "tool_calls": [],
            "reasoning_content": None,
            "encrypted_content": None,
            "token_usage": usage,
        }


def _agent_harness(model_id: str, cfg: ProviderConfig, adapter: Any):
    return SimpleNamespace(
        config=SimpleNamespace(default_model=model_id),
        registry={model_id: cfg},
        provider_mesh=SimpleNamespace(_adapters={model_id: adapter}),
    )


class TestAgentReasoningReplay:
    async def test_reasoning_content_replayed_in_history(self):
        adapter = StubReasoningAdapter()
        cfg = _cfg(model_id="test-model")
        agent = ReActAgent(
            _agent_harness("test-model", cfg, adapter),
            tool_system=None,
            model_id="test-model",
        )
        async for _ in agent.run("do something"):
            pass

        assert len(adapter.calls) == 2
        history = adapter.calls[1]["messages"]
        assistant_msgs = [m for m in history if m["role"] == "assistant"]
        assert assistant_msgs, "expected an assistant message in history"
        assert assistant_msgs[0]["reasoning_content"] == "deep thought"
        assert assistant_msgs[0]["encrypted_content"] == "opaque-ciphertext"
        assert assistant_msgs[0]["content"] == "I should look around first."
        assert "tool_calls" in assistant_msgs[0]

    async def test_encrypted_content_replayed_in_reflective_history(self):
        adapter = StubReasoningAdapter()
        cfg = _cfg(model_id="test-model")
        agent = ReflectiveAgent(
            _agent_harness("test-model", cfg, adapter),
            tool_system=None,
            model_id="test-model",
        )
        async for _ in agent.run("do something"):
            pass

        history = adapter.calls[-1]["messages"]
        assistant_msgs = [m for m in history if m["role"] == "assistant"]
        assert assistant_msgs, "expected an assistant message in history"
        assert assistant_msgs[0]["reasoning_content"] == "deep thought"
        assert assistant_msgs[0]["encrypted_content"] == "opaque-ciphertext"
        assert assistant_msgs[0]["content"] == "I should look around first."

    async def test_reasoning_content_omitted_when_absent(self):
        class _NoReasoning(StubReasoningAdapter):
            async def chat_complete(self, messages=None, **kwargs):
                result = await super().chat_complete(messages, **kwargs)
                result["reasoning_content"] = None
                result["encrypted_content"] = None
                return result

        adapter = _NoReasoning()
        cfg = _cfg(model_id="test-model")
        agent = ReActAgent(
            _agent_harness("test-model", cfg, adapter),
            tool_system=None,
            model_id="test-model",
        )
        async for _ in agent.run("do something"):
            pass

        history = adapter.calls[1]["messages"]
        assistant_msgs = [m for m in history if m["role"] == "assistant"]
        assert "reasoning_content" not in assistant_msgs[0]
        assert "encrypted_content" not in assistant_msgs[0]


# ================================================================
# Prompt-cache observability: capability flag
# ================================================================


class TestPromptCacheConfig:
    def test_kimi_and_deepseek_presets_support_prompt_cache(self):
        for cfg in (
            KIMI_K27_CODE,
            KIMI_K27_HIGHSPEED,
            KIMI_K3,
            DEEPSEEK_V4_PRO,
            DEEPSEEK_V4_FLASH,
        ):
            assert cfg.supports_prompt_cache is True, cfg.model_id

    def test_other_presets_do_not_support_prompt_cache(self):
        for cfg in (GLM_52_CODE, MINIMAX_M3, QWEN_37_MAX, QWEN_38_MAX):
            assert cfg.supports_prompt_cache is False, cfg.model_id

    def test_default_is_false(self):
        cfg = ProviderConfig(model_id="m", provider="p", api_key="k")
        assert cfg.supports_prompt_cache is False
        assert ModelCapabilities().supports_prompt_cache is False

    def test_capabilities_property_passes_flag_through(self):
        assert KIMI_K3.capabilities.supports_prompt_cache is True
        assert GLM_52_CODE.capabilities.supports_prompt_cache is False

    def test_to_dict_exposes_flag(self):
        assert KIMI_K27_CODE.to_dict()["supports_prompt_cache"] is True
        assert (
            KIMI_K27_CODE.capabilities.to_dict()["supports_prompt_cache"]
            is True
        )


# ================================================================
# Prompt-cache observability: usage parsing
# ================================================================


class TestPromptCacheUsageParsing:
    async def test_moonshot_cached_tokens_parsed(self):
        # OpenAI/Moonshot shape: prompt_tokens_details.cached_tokens
        usage = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=2,
            prompt_tokens_details=SimpleNamespace(cached_tokens=8),
        )
        response = _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None), usage=usage
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.chat_complete(prompt="hi")
        token_usage = result["token_usage"]
        assert token_usage["prompt_tokens"] == 10
        assert token_usage["cached_tokens"] == 8
        assert token_usage["prompt_cache_hit_tokens"] == 0
        assert token_usage["prompt_cache_miss_tokens"] == 0

    async def test_moonshot_cached_tokens_dict_details(self):
        # Some SDKs leave prompt_tokens_details as a plain dict.
        usage = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=2,
            prompt_tokens_details={"cached_tokens": 6},
        )
        response = _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None), usage=usage
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.chat_complete(prompt="hi")
        assert result["token_usage"]["cached_tokens"] == 6

    async def test_deepseek_cache_hit_miss_parsed(self):
        # DeepSeek shape: top-level prompt_cache_hit/miss_tokens
        usage = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=2,
            prompt_cache_hit_tokens=8,
            prompt_cache_miss_tokens=2,
        )
        response = _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None), usage=usage
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.chat_complete(prompt="hi")
        token_usage = result["token_usage"]
        assert token_usage["cached_tokens"] == 0
        assert token_usage["prompt_cache_hit_tokens"] == 8
        assert token_usage["prompt_cache_miss_tokens"] == 2

    async def test_usage_without_cache_fields_parses_as_zero(self):
        # Backward compat: old payloads parse identically, cache fields 0.
        adapter, _ = _make_adapter(_cfg())
        result = await adapter.chat_complete(prompt="hi")
        token_usage = result["token_usage"]
        assert token_usage["prompt_tokens"] == 3
        assert token_usage["completion_tokens"] == 2
        assert token_usage["cached_tokens"] == 0
        assert token_usage["prompt_cache_hit_tokens"] == 0
        assert token_usage["prompt_cache_miss_tokens"] == 0

    async def test_complete_returns_cache_fields(self):
        usage = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=2,
            prompt_cache_hit_tokens=5,
            prompt_cache_miss_tokens=5,
        )
        response = _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None), usage=usage
        )
        adapter, _ = _make_adapter(_cfg(), response)
        result = await adapter.complete("hi")
        assert result["prompt_cache_hit_tokens"] == 5
        assert result["prompt_cache_miss_tokens"] == 5
        assert result["cached_tokens"] == 0

    async def test_last_usage_recorded_on_adapter(self):
        usage = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=2,
            prompt_tokens_details=SimpleNamespace(cached_tokens=8),
        )
        response = _make_complete_response(
            SimpleNamespace(content="ok", tool_calls=None), usage=usage
        )
        adapter, _ = _make_adapter(_cfg(), response)
        assert adapter.last_usage is None
        await adapter.chat_complete(prompt="hi")
        assert adapter.last_usage == {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "cached_tokens": 8,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 0,
        }

    async def test_stream_usage_chunk_captured(self):
        # Providers that append a final usage-only chunk (no choices).
        content_chunk = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))],
            usage=None,
        )
        usage_chunk = SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=1,
                prompt_cache_hit_tokens=7,
                prompt_cache_miss_tokens=3,
            ),
        )

        class _Stream:
            def __aiter__(self):
                async def _gen():
                    yield content_chunk
                    yield usage_chunk

                return _gen()

        completions = FakeCompletions()

        async def _create(**kwargs):
            completions.calls.append(kwargs)
            return _Stream()

        completions.create = _create
        adapter = OpenAIAdapter(_cfg())
        adapter._client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )
        chunks = [c async for c in adapter.stream_completion("hi")]
        assert chunks == ["hi"]
        assert adapter.last_usage == {
            "prompt_tokens": 10,
            "completion_tokens": 1,
            "cached_tokens": 0,
            "prompt_cache_hit_tokens": 7,
            "prompt_cache_miss_tokens": 3,
        }


# ================================================================
# Prompt-cache observability: cost tracker summary
# ================================================================


class TestCostTrackerCacheSummary:
    def test_cache_hit_rate_aggregated(self):
        tracker = CostTracker()
        # Moonshot shape on one model, DeepSeek shape on another.
        tracker.record_usage("kimi", 100, 10, cached_tokens=40)
        tracker.record_usage(
            "deepseek", 100, 10,
            prompt_cache_hit_tokens=60, prompt_cache_miss_tokens=40,
        )
        cache = tracker.get_cache_summary()
        assert cache["prompt_tokens"] == 200
        assert cache["cache_hit_tokens"] == 100
        assert cache["cache_miss_tokens"] == 40
        assert cache["cache_hit_rate"] == 0.5

    def test_cache_summary_in_cost_summary(self):
        tracker = CostTracker()
        tracker.record_usage("kimi", 100, 10, cached_tokens=25)
        summary = tracker.get_cost_summary()
        assert summary["cache"]["cache_hit_tokens"] == 25
        assert summary["cache"]["cache_hit_rate"] == 0.25

    def test_records_without_cache_fields_rate_zero(self):
        # Backward compat: old-style records yield a zeroed summary.
        tracker = CostTracker()
        tracker.record_usage("model_a", 1000, 500, 0.001, 0.002)
        cache = tracker.get_cache_summary()
        assert cache["prompt_tokens"] == 1000
        assert cache["cache_hit_tokens"] == 0
        assert cache["cache_hit_rate"] == 0.0

    def test_empty_tracker_rate_zero(self):
        cache = CostTracker().get_cache_summary()
        assert cache["prompt_tokens"] == 0
        assert cache["cache_hit_rate"] == 0.0
