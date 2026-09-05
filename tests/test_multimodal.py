"""
Multimodal (vision) + reasoning_effort support — Test Suite

Covers:
  - ProviderConfig: supports_reasoning_effort / reasoning_efforts fields,
    preset values, to_dict exposure
  - OpenAIAdapter: image content-parts message shape, capability guards
    (ValueError before any API call), reasoning_effort passthrough
  - ProviderMesh: capability pre-flight rejects images/reasoning_effort
    for incapable models before spending tokens
  - BaseAgent: images folded into the first user message as content parts;
    reasoning_effort forwarded to the adapter call
  - Web layer: /api/models exposes the new fields; /api/query validates
    images/reasoning_effort (400s); direct-mode passthrough of both kwargs

All tests run OFFLINE with fake clients/stubs. No API keys or network.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_multimodal.py -v
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Optional

import pytest
from flask import Flask

from model_harness.agents.react import ReActAgent
from model_harness.core.config import (
    DEEPSEEK_V4_FLASH,
    DEEPSEEK_V4_FLASH_VISION_EXP,
    DEEPSEEK_V4_PRO,
    GLM_52_CODE,
    GLM_53_FLASH,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    KIMI_K3,
    MINIMAX_M3,
    QWEN_37_MAX,
    QWEN_38_MAX,
    ProviderConfig,
)
from model_harness.mesh.adapter import OpenAIAdapter
from model_harness.mesh.mesh import ProviderMesh
from model_harness.web import routes as routes_module
from model_harness.web.routes import register_routes

PNG_DATA_URL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAA="


# ================================================================
# Fakes / stubs
# ================================================================


def _make_stream(text: str = "chunk"):
    """Build a fake streaming response (async-iterable of chunks)."""
    chunk = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
    )

    class _Stream:
        def __aiter__(self):
            async def _gen():
                yield chunk

            return _gen()

    return _Stream()


def _make_complete_response(content: str = "ok"):
    """Build a fake non-streaming chat completion response."""
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=None)
            )
        ],
        usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2),
        model="test-model",
    )


class FakeCompletions:
    """Captures create() kwargs and returns canned responses."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return _make_stream()
        return _make_complete_response()


class FakeClient:
    def __init__(self) -> None:
        self.completions = FakeCompletions()
        self.chat = SimpleNamespace(completions=self.completions)


def _make_adapter(cfg: ProviderConfig) -> tuple[OpenAIAdapter, FakeCompletions]:
    """OpenAIAdapter with a pre-injected fake OpenAI client."""
    adapter = OpenAIAdapter(cfg)
    fake = FakeClient()
    adapter._client = fake
    return adapter, fake.completions


def _vision_cfg(**overrides) -> ProviderConfig:
    base = dict(
        model_id="vision-model",
        provider="kimi",
        api_key_env="TEST_KEY",
        api_key="test",
        supports_vision=True,
        supports_reasoning_effort=True,
        reasoning_efforts=["low", "max"],
    )
    base.update(overrides)
    return ProviderConfig(**base)


def _plain_cfg(**overrides) -> ProviderConfig:
    base = dict(
        model_id="plain-model",
        provider="kimi",
        api_key_env="TEST_KEY",
        api_key="test",
        supports_vision=False,
        supports_reasoning_effort=False,
    )
    base.update(overrides)
    return ProviderConfig(**base)


# ================================================================
# ProviderConfig / presets
# ================================================================


class TestProviderConfigFields:
    def test_defaults_are_conservative(self):
        cfg = ProviderConfig(model_id="m", provider="p", api_key="k")
        assert cfg.supports_reasoning_effort is False
        assert cfg.reasoning_efforts == []

    def test_to_dict_exposes_new_fields(self):
        d = KIMI_K3.to_dict()
        assert "supports_reasoning_effort" in d
        assert "reasoning_efforts" in d

    def test_kimi_k3_preset(self):
        assert KIMI_K3.supports_vision is True
        assert KIMI_K3.supports_reasoning_effort is True
        # Kimi docs: K3 accepts reasoning_effort low/high/max.
        assert KIMI_K3.reasoning_efforts == ["low", "high", "max"]

    def test_deepseek_v4_presets(self):
        for cfg in (DEEPSEEK_V4_PRO, DEEPSEEK_V4_FLASH):
            assert cfg.supports_reasoning_effort is True
            assert cfg.reasoning_efforts == ["low", "medium", "high", "max"]

    def test_deepseek_v4_text_only_and_vision_split(self):
        # Only the -vision-exp variant accepts images; the base flash/pro
        # models are text-only (api-docs.deepseek.com/guides/vision).
        assert DEEPSEEK_V4_PRO.supports_vision is False
        assert DEEPSEEK_V4_FLASH.supports_vision is False
        v = DEEPSEEK_V4_FLASH_VISION_EXP
        assert v.model_id == "deepseek-v4-flash-vision-exp"
        assert v.supports_vision is True
        assert v.supports_tools is True
        # Vision model mirrors flash pricing (peak card).
        assert v.cost_per_1k_input == DEEPSEEK_V4_FLASH.cost_per_1k_input
        assert v.cost_per_1k_output == DEEPSEEK_V4_FLASH.cost_per_1k_output
        assert v.reasoning_efforts == ["low", "medium", "high", "max"]

    def test_glm_53_flash_preset(self):
        v = GLM_53_FLASH
        assert v.model_id == "glm-5.3-flash"
        # Served from the z.ai coding endpoint (same funded package as
        # GLM-5.2/5.3), not the standard api/paas/v4 endpoint.
        assert v.api_base == "https://api.z.ai/api/coding/paas/v4"
        assert v.supports_vision is True
        assert v.supports_tools is True
        assert v.max_context_window == 1_048_576
        assert v.reasoning_efforts == ["low", "high", "max"]

    def test_unverified_models_stay_unsupported(self):
        # Conservative: no verified reasoning_effort support for these.
        for cfg in (
            KIMI_K27_CODE,
            KIMI_K27_HIGHSPEED,
            MINIMAX_M3,
            QWEN_37_MAX,
        ):
            assert cfg.supports_reasoning_effort is False
            assert cfg.reasoning_efforts == []

    def test_glm_preset_supports_effort_levels(self):
        # z.ai GLM 5.2: thinking toggle + effort levels (z.ai docs:
        # thinking={"type": "enabled"} + reasoning_effort="high").
        assert GLM_52_CODE.supports_reasoning_effort is True
        assert GLM_52_CODE.reasoning_efforts == ["high", "max"]

    def test_qwen_38_max_preset(self):
        # Qwen 3.8 Max: full multimodal surface — vision, tools, thinking
        # toggle (default ON) and the complete effort scale.
        assert QWEN_38_MAX.model_id == "qwen3.8-max"
        assert QWEN_38_MAX.provider == "qwen"
        assert QWEN_38_MAX.supports_tools is True
        assert QWEN_38_MAX.supports_vision is True
        assert QWEN_38_MAX.supports_thinking_toggle is True
        assert QWEN_38_MAX.thinking_default is True
        assert QWEN_38_MAX.supports_reasoning_effort is True
        assert QWEN_38_MAX.reasoning_efforts == ["low", "medium", "high", "max"]
        d = QWEN_38_MAX.to_dict()
        assert d["supports_vision"] is True
        assert d["supports_thinking_toggle"] is True
        assert d["thinking_default"] is True
        assert d["reasoning_efforts"] == ["low", "medium", "high", "max"]


# ================================================================
# Adapter: multimodal + reasoning
# ================================================================


class TestAdapterMultimodal:
    async def test_images_build_content_parts(self):
        adapter, completions = _make_adapter(_vision_cfg())
        chunks = [
            c
            async for c in adapter.stream_completion(
                "describe this", images=[PNG_DATA_URL]
            )
        ]
        assert chunks == ["chunk"]
        user_msg = completions.calls[0]["messages"][-1]
        assert user_msg["role"] == "user"
        content = user_msg["content"]
        assert isinstance(content, list)
        assert content[0] == {"type": "text", "text": "describe this"}
        assert content[1] == {
            "type": "image_url",
            "image_url": {"url": PNG_DATA_URL},
        }

    async def test_no_images_keeps_plain_string(self):
        adapter, completions = _make_adapter(_vision_cfg())
        async for _ in adapter.stream_completion("hello"):
            pass
        user_msg = completions.calls[0]["messages"][-1]
        assert user_msg["content"] == "hello"

    async def test_images_rejected_on_non_vision_model(self):
        adapter, completions = _make_adapter(_plain_cfg())
        with pytest.raises(ValueError, match="does not support image input"):
            async for _ in adapter.stream_completion(
                "hi", images=[PNG_DATA_URL]
            ):
                pass
        # Guard fires before any API call
        assert completions.calls == []

    async def test_chat_complete_images_in_built_message(self):
        adapter, completions = _make_adapter(_vision_cfg())
        await adapter.chat_complete(prompt="look", images=[PNG_DATA_URL])
        user_msg = completions.calls[0]["messages"][-1]
        assert isinstance(user_msg["content"], list)
        assert user_msg["content"][1]["type"] == "image_url"

    async def test_chat_complete_images_appended_to_history(self):
        adapter, completions = _make_adapter(_vision_cfg())
        history = [{"role": "user", "content": "earlier"}]
        await adapter.chat_complete(messages=history, images=[PNG_DATA_URL])
        sent = completions.calls[0]["messages"]
        assert sent[0] == {"role": "user", "content": "earlier"}
        appended = sent[-1]
        assert appended["role"] == "user"
        assert appended["content"] == [
            {"type": "image_url", "image_url": {"url": PNG_DATA_URL}}
        ]
        # Original history object untouched
        assert history == [{"role": "user", "content": "earlier"}]

    async def test_chat_complete_images_rejected_on_non_vision(self):
        adapter, completions = _make_adapter(_plain_cfg())
        with pytest.raises(ValueError, match="does not support image input"):
            await adapter.chat_complete(prompt="hi", images=[PNG_DATA_URL])
        assert completions.calls == []


class TestAdapterReasoningEffort:
    async def test_reasoning_effort_passed_through_stream(self):
        adapter, completions = _make_adapter(_vision_cfg())
        async for _ in adapter.stream_completion("hi", reasoning_effort="max"):
            pass
        assert completions.calls[0]["extra_body"] == {"reasoning_effort": "max"}

    async def test_reasoning_effort_passed_through_chat_complete(self):
        adapter, completions = _make_adapter(_vision_cfg())
        await adapter.chat_complete(prompt="hi", reasoning_effort="low")
        assert completions.calls[0]["extra_body"] == {"reasoning_effort": "low"}

    async def test_reasoning_effort_absent_by_default(self):
        adapter, completions = _make_adapter(_vision_cfg())
        await adapter.chat_complete(prompt="hi")
        assert "reasoning_effort" not in completions.calls[0]

    async def test_reasoning_effort_rejected_when_unsupported(self):
        adapter, completions = _make_adapter(_plain_cfg())
        with pytest.raises(ValueError, match="does not support reasoning_effort"):
            await adapter.chat_complete(prompt="hi", reasoning_effort="max")
        assert completions.calls == []

    async def test_reasoning_effort_rejected_invalid_value(self):
        adapter, completions = _make_adapter(_vision_cfg())
        with pytest.raises(ValueError, match="Invalid reasoning_effort"):
            await adapter.chat_complete(prompt="hi", reasoning_effort="ludicrous")
        assert completions.calls == []


# ================================================================
# Mesh capability pre-flight
# ================================================================


class TestMeshCapabilityValidation:
    def _mesh(self, configs: list[ProviderConfig]) -> ProviderMesh:
        harness = SimpleNamespace(
            registry={c.model_id: c for c in configs}
        )
        return ProviderMesh(harness)

    async def _collect(self, agen) -> list[str]:
        return [chunk async for chunk in agen]

    async def test_images_rejected_for_non_vision_bypass_model(self):
        mesh = self._mesh([_plain_cfg()])
        with pytest.raises(ValueError, match="does not support image input"):
            await self._collect(
                mesh.query(
                    "hi", model_id="plain-model", images=[PNG_DATA_URL]
                )
            )

    async def test_reasoning_effort_rejected_for_unsupported_model(self):
        mesh = self._mesh([_plain_cfg()])
        with pytest.raises(ValueError, match="does not support reasoning_effort"):
            await self._collect(
                mesh.query("hi", model_id="plain-model", reasoning_effort="max")
            )

    async def test_invalid_effort_value_rejected_by_mesh(self):
        mesh = self._mesh([_vision_cfg()])
        with pytest.raises(ValueError, match="Invalid reasoning_effort"):
            await self._collect(
                mesh.query(
                    "hi", model_id="vision-model", reasoning_effort="ludicrous"
                )
            )

    async def test_strategy_path_rejects_when_no_vision_candidates(self):
        mesh = self._mesh([_plain_cfg()])
        with pytest.raises(ValueError, match="no vision-capable models"):
            await self._collect(mesh.query("hi", images=[PNG_DATA_URL]))


# ================================================================
# Agent: images + reasoning_effort plumbing
# ================================================================


class StubChatAdapter:
    """Minimal chat adapter recording calls (test_phase3 pattern)."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def chat_complete(
        self, messages: Optional[list[dict]] = None, **kwargs: Any
    ) -> dict:
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return {
            "content": "FINAL_ANSWER: done",
            "tool_calls": [],
            "token_usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


def _agent_harness(model_id: str, cfg: ProviderConfig, adapter: Any):
    return SimpleNamespace(
        config=SimpleNamespace(default_model=model_id),
        registry={model_id: cfg},
        provider_mesh=SimpleNamespace(_adapters={model_id: adapter}),
    )


class TestAgentMultimodal:
    async def _run_agent(self, agent) -> None:
        async for _ in agent.run("What is in this image?"):
            pass

    async def test_first_user_message_uses_content_parts(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
            images=[PNG_DATA_URL],
        )
        await self._run_agent(agent)
        messages = adapter.calls[0]["messages"]
        user_msg = next(m for m in messages if m["role"] == "user")
        content = user_msg["content"]
        assert isinstance(content, list)
        assert content[0] == {"type": "text", "text": "What is in this image?"}
        assert content[1] == {
            "type": "image_url",
            "image_url": {"url": PNG_DATA_URL},
        }

    async def test_no_images_keeps_plain_string(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
        )
        await self._run_agent(agent)
        user_msg = next(
            m for m in adapter.calls[0]["messages"] if m["role"] == "user"
        )
        assert user_msg["content"] == "What is in this image?"

    async def test_reasoning_effort_forwarded_to_adapter(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
            reasoning_effort="max",
        )
        await self._run_agent(agent)
        assert adapter.calls[0]["kwargs"].get("reasoning_effort") == "max"

    async def test_reasoning_effort_absent_by_default(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
        )
        await self._run_agent(agent)
        assert "reasoning_effort" not in adapter.calls[0]["kwargs"]


# ================================================================
# Web layer: /api/models exposure + /api/query validation
# ================================================================


class StubWebHarness:
    """Harness stub exposing a registry of the real presets."""

    def __init__(self) -> None:
        self.registry: dict[str, ProviderConfig] = {
            KIMI_K3.model_id: KIMI_K3,
            KIMI_K27_CODE.model_id: KIMI_K27_CODE,
        }
        self.config = SimpleNamespace(default_model=KIMI_K3.model_id)

    def list_models(self) -> list[str]:
        return list(self.registry)


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Flask test client. The workspace root is pointed at a temp dir so
    the self-workspace moat stays OFF (root != the app's own source) —
    these tests exercise request VALIDATION, which is what real customers
    hit in their own workspaces. The moat's deny path is covered by
    tests/test_self_reflection.py. The global root is restored afterwards.
    """
    from model_harness.tools.ported import common as ported_common

    old_root = ported_common.WORKSPACE_ROOT
    ported_common.set_workspace_root(tmp_path)
    app = Flask(__name__)
    app.secret_key = "test"
    register_routes(app)
    harness = StubWebHarness()
    monkeypatch.setattr(routes_module, "get_harness", lambda: harness)
    try:
        yield app.test_client()
    finally:
        ported_common.set_workspace_root(old_root)


class TestModelsEndpoint:
    def test_models_expose_reasoning_fields(self, client):
        resp = client.get("/api/models")
        assert resp.status_code == 200
        models = {m["id"]: m for m in resp.get_json()["models"]}
        k3 = models["k3"]
        assert k3["supports_reasoning_effort"] is True
        assert k3["reasoning_efforts"] == ["low", "high", "max"]
        assert k3["supports_vision"] is True
        k27 = models["kimi-for-coding"]
        assert k27["supports_reasoning_effort"] is False
        assert k27["reasoning_efforts"] == []


class TestQueryValidation:
    def test_images_rejected_on_non_vision_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "kimi-for-coding",
            "images": [PNG_DATA_URL],
        })
        assert resp.status_code == 400
        assert "does not support image input" in resp.get_json()["error"]

    def test_too_many_images_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "k3",
            "images": [PNG_DATA_URL] * 5,
        })
        assert resp.status_code == 400
        assert "At most 4 images" in resp.get_json()["error"]

    def test_oversized_image_payload_rejected(self, client):
        big = "data:image/png;base64," + ("A" * (10 * 1024 * 1024))
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "k3",
            "images": [big],
        })
        assert resp.status_code == 400
        assert "too large" in resp.get_json()["error"]

    def test_reasoning_effort_rejected_on_unsupported_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "kimi-for-coding",
            "reasoning_effort": "max",
        })
        assert resp.status_code == 400
        assert "does not support reasoning_effort" in resp.get_json()["error"]

    def test_reasoning_effort_invalid_value_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "k3",
            "reasoning_effort": "medium",  # k3 allows only low/high/max
        })
        assert resp.status_code == 400
        assert "invalid reasoning_effort" in resp.get_json()["error"]

    def test_non_list_images_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "k3",
            "images": "not-a-list",
        })
        assert resp.status_code == 400


class StubStreamHarness:
    """Harness stub for the direct-mode streaming path."""

    def __init__(self) -> None:
        self.provider_mesh = SimpleNamespace(
            _last_usage={}, _last_cost=0.0, _last_successful_model="k3"
        )
        self.calls: list[dict] = []

    async def query_stream(self, prompt: str, *, model_id=None, **kwargs):
        self.calls.append({"prompt": prompt, "model_id": model_id, **kwargs})
        yield "answer chunk"


class TestDirectStreamPassthrough:
    async def test_images_and_effort_reach_query_stream(self):
        harness = StubStreamHarness()
        events = [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                "describe",
                model_id="k3",
                temperature=None,
                session_id=None,
                images=[PNG_DATA_URL],
                reasoning_effort="max",
            )
        ]
        call = harness.calls[0]
        assert call["images"] == [PNG_DATA_URL]
        assert call["reasoning_effort"] == "max"
        assert any('"content"' in e for e in events)
        assert any('"done"' in e for e in events)


class TestDirectStreamSanitization:
    """Fix 8: internal-protocol leakage never reaches the direct-mode
    stream or the persisted history."""

    @staticmethod
    def _content_text(events):
        import json

        parts = []
        for e in events:
            if '"event": "content"' not in e:
                continue
            payload = json.loads(e[len("data: "):])
            parts.append(payload["data"])
        return "".join(parts)

    async def test_leaked_protocol_lines_never_reach_the_stream(self):
        class LeakyHarness(StubStreamHarness):
            async def query_stream(self, prompt, *, model_id=None, **kwargs):
                self.calls.append(
                    {"prompt": prompt, "model_id": model_id, **kwargs}
                )
                yield "Hello there.\n[TOOL RESULT]: wrote 3718 bytes\n"
                yield "World.\n"
                yield "Next time: plan something else."

        harness = LeakyHarness()
        events = [
            evt
            async for evt in routes_module._direct_stream_async(
                harness, "hi", model_id="k3", temperature=None,
                session_id=None,
            )
        ]
        content = self._content_text(events)
        assert "[TOOL RESULT]" not in content
        assert "Hello there." in content
        assert "World." in content
        assert "Next time:" not in content
        assert any('"done"' in e for e in events)

    async def test_leaked_pipe_markup_stripped(self):
        class LeakyHarness(StubStreamHarness):
            async def query_stream(self, prompt, *, model_id=None, **kwargs):
                self.calls.append(
                    {"prompt": prompt, "model_id": model_id, **kwargs}
                )
                yield (
                    "Here you go.\n"
                    "<\uFF5Ctool_calls\uFF5C>\n"
                    "<\uFF5Cinvoke name=\"read_file\"\uFF5C>\n"
                    "</\uFF5Cinvoke\uFF5C>\n"
                    "</\uFF5Ctool_calls\uFF5C>\n"
                    "That is the file.\n"
                )

        harness = LeakyHarness()
        events = [
            evt
            async for evt in routes_module._direct_stream_async(
                harness, "hi", model_id="k3", temperature=None,
                session_id=None,
            )
        ]
        content = self._content_text(events)
        assert "\uFF5C" not in content
        assert "Here you go." in content
        assert "That is the file." in content
        assert any('"done"' in e for e in events)


class StubMemorySystems:
    """Memory-systems stub for direct-mode recall injection tests."""

    def __init__(self, items=None, fail: bool = False) -> None:
        self._items = items or []
        self._fail = fail
        self.calls = 0

    async def retrieve(self, query: str = "", top_k: int = 5):
        self.calls += 1
        if self._fail:
            raise RuntimeError("memory system down (fake)")
        return self._items


class TestDirectStreamMemoryRecall:
    """Memory injection into the direct-mode system prompt."""

    def _harness(self, *, config_flag, memory):
        harness = StubStreamHarness()
        harness.config = SimpleNamespace(
            direct_chat_memory_recall=config_flag
        )
        harness.memory_systems = memory
        return harness

    async def _run(self, harness, **kwargs):
        return [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                "what is my name",
                model_id="k3",
                temperature=None,
                session_id=None,
                **kwargs,
            )
        ]

    async def test_memories_injected_when_enabled(self):
        memory = StubMemorySystems(
            items=[SimpleNamespace(content="my name is Gilles")]
        )
        harness = self._harness(config_flag=True, memory=memory)
        events = await self._run(harness)
        call = harness.calls[0]
        assert "=== Relevant memory ===" in call["system_prompt"]
        assert "my name is Gilles" in call["system_prompt"]
        assert memory.calls == 1
        assert any('"content"' in e for e in events)

    async def test_injection_skipped_when_config_off(self):
        memory = StubMemorySystems(
            items=[SimpleNamespace(content="my name is Gilles")]
        )
        harness = self._harness(config_flag=False, memory=memory)
        await self._run(harness)
        assert "system_prompt" not in harness.calls[0]
        assert memory.calls == 0

    async def test_per_request_override_disables_injection(self):
        memory = StubMemorySystems(
            items=[SimpleNamespace(content="my name is Gilles")]
        )
        harness = self._harness(config_flag=True, memory=memory)
        await self._run(harness, memory_recall=False)
        assert "system_prompt" not in harness.calls[0]
        assert memory.calls == 0

    async def test_memory_failure_is_fail_open(self):
        memory = StubMemorySystems(fail=True)
        harness = self._harness(config_flag=True, memory=memory)
        events = await self._run(harness)
        # Query still streams and completes; no memory block injected.
        assert "system_prompt" not in harness.calls[0]
        assert any('"content"' in e for e in events)
        assert any('"done"' in e for e in events)

    async def test_no_memory_system_means_no_block(self):
        harness = self._harness(config_flag=True, memory=None)
        events = await self._run(harness)
        assert "system_prompt" not in harness.calls[0]
        assert any('"done"' in e for e in events)


class TestDirectStreamHistory:
    """Server-side session history for direct-mode chat."""

    def _harness(self, *, enabled=True, max_turns=20):
        harness = StubStreamHarness()
        harness.config = SimpleNamespace(
            direct_chat_history_enabled=enabled,
            direct_chat_history_max_turns=max_turns,
        )
        return harness

    @pytest.fixture
    def store(self, monkeypatch):
        """Isolate each test with a fresh session store."""
        # S4.3 split: _direct_stream_async lives in direct_chat now,
        # so the store patch targets that module's binding.
        from model_harness.web import direct_chat as routes_query
        from model_harness.web.sessions import ChatSessionStore

        store = ChatSessionStore()
        monkeypatch.setattr(
            routes_query, "get_session_store", lambda: store
        )
        return store

    async def _run(self, harness, prompt, session_id):
        return [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                prompt,
                model_id="k3",
                temperature=None,
                session_id=session_id,
            )
        ]

    async def test_second_query_includes_first_turn(self, store):
        harness = self._harness()
        await self._run(harness, "first question", "s1")
        await self._run(harness, "second question", "s1")
        messages = harness.calls[1]["messages"]
        assert messages[0] == {"role": "user", "content": "first question"}
        assert messages[1] == {
            "role": "assistant",
            "content": "answer chunk",
        }
        assert messages[-1] == {"role": "user", "content": "second question"}

    async def test_sessions_are_isolated(self, store):
        harness = self._harness()
        await self._run(harness, "session A secret", "A")
        await self._run(harness, "session B question", "B")
        messages_b = harness.calls[1]["messages"]
        assert messages_b == [{"role": "user", "content": "session B question"}]

    async def test_turn_cap_trims_oldest(self, store):
        harness = self._harness(max_turns=4)
        for i in range(4):
            await self._run(harness, f"question {i}", "s1")
        # After 4 exchanges the store holds only the newest 4 turns
        turns = store.get_turns("s1")
        assert len(turns) == 4
        assert turns[0] == {"role": "user", "content": "question 2"}
        # The 4th request carried the trimmed history (exchanges 1-2)
        # plus the new prompt
        messages = harness.calls[3]["messages"]
        assert len(messages) == 5
        assert messages[0]["content"] == "question 1"

    async def test_disabled_config_sends_no_history(self, store):
        harness = self._harness(enabled=False)
        await self._run(harness, "first", "s1")
        await self._run(harness, "second", "s1")
        for call in harness.calls:
            assert "messages" not in call
        assert store.get_turns("s1") == []

    async def test_store_failure_is_fail_open(self, store, monkeypatch):
        monkeypatch.setattr(
            store,
            "get_turns",
            lambda sid: (_ for _ in ()).throw(RuntimeError("store down")),
        )
        harness = self._harness()
        events = await self._run(harness, "hello", "s1")
        # Query still streams; messages fall back to just the current prompt
        assert harness.calls[0]["messages"] == [
            {"role": "user", "content": "hello"}
        ]
        assert any('"content"' in e for e in events)
        assert any('"done"' in e for e in events)


class TestMemoryProposalExtraction:
    """Heuristic remember-intent extraction (conservative)."""

    @pytest.mark.parametrize("prompt,fact", [
        ("remember that my editor is Neovim", "my editor is Neovim"),
        ("Remember: the deploy runs at 3am", "the deploy runs at 3am"),
        ("remember this, the wifi password is on the fridge",
         "the wifi password is on the fridge"),
        ("don't forget the retro is on Tuesday", "the retro is on Tuesday"),
        ("please note that Anna prefers dark mode",
         "Anna prefers dark mode"),
        ("memorize the release tag format vYYYY.MM",
         "the release tag format vYYYY.MM"),
        ("add the staging IP is 10.0.4.21 to memory",
         "the staging IP is 10.0.4.21"),
        ("keep in mind that Tom commutes by bus", "Tom commutes by bus"),
    ])
    def test_explicit_intents_extract_fact(self, prompt, fact):
        from model_harness.web.memory_proposals import (
            extract_memory_proposal,
        )
        assert extract_memory_proposal(prompt) == fact

    @pytest.mark.parametrize("prompt", [
        "remember",                       # nothing to extract
        "remember that x",                # too short to be usable
        "what should I remember for the exam?",   # question, not intent
        "do you remember my name?",       # recall, not a write intent
        "tell me about memory management in Linux",
        "",
    ])
    def test_non_intents_yield_no_proposal(self, prompt):
        from model_harness.web.memory_proposals import (
            extract_memory_proposal,
        )
        assert extract_memory_proposal(prompt) is None


class TestDirectStreamMemoryProposals:
    """Remember-intent short-circuit in the direct query path."""

    def _harness(self, *, proposals=True, max_turns=20):
        harness = StubStreamHarness()
        harness.config = SimpleNamespace(
            direct_chat_memory_proposals=proposals,
            direct_chat_history_enabled=True,
            direct_chat_history_max_turns=max_turns,
        )
        return harness

    @pytest.fixture
    def store(self, monkeypatch):
        # S4.3 split: _direct_stream_async lives in direct_chat now,
        # so the store patch targets that module's binding.
        from model_harness.web import direct_chat as routes_query
        from model_harness.web.sessions import ChatSessionStore

        store = ChatSessionStore()
        monkeypatch.setattr(
            routes_query, "get_session_store", lambda: store
        )
        return store

    async def _run(self, harness, prompt, session_id="s1"):
        return [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                prompt,
                model_id="k3",
                temperature=None,
                session_id=session_id,
            )
        ]

    async def test_remember_intent_proposes_without_model_call(self, store):
        harness = self._harness()
        events = await self._run(harness, "remember that my editor is Neovim")
        proposal = [e for e in events if '"memory_proposal"' in e]
        assert len(proposal) == 1
        assert "my editor is Neovim" in proposal[0]
        assert harness.calls == []  # model never invoked
        assert any('"done"' in e for e in events)

    async def test_normal_prompt_calls_model_as_before(self, store):
        harness = self._harness()
        events = await self._run(harness, "what is my editor")
        assert not any('"memory_proposal"' in e for e in events)
        assert len(harness.calls) == 1
        assert any('"content"' in e for e in events)

    async def test_disabled_config_processes_normally(self, store):
        harness = self._harness(proposals=False)
        events = await self._run(harness, "remember that my editor is Neovim")
        assert not any('"memory_proposal"' in e for e in events)
        assert len(harness.calls) == 1

    async def test_bare_remember_processes_normally(self, store):
        harness = self._harness()
        events = await self._run(harness, "remember")
        assert not any('"memory_proposal"' in e for e in events)
        assert len(harness.calls) == 1

    async def test_proposal_turn_recorded_in_session(self, store):
        harness = self._harness()
        await self._run(harness, "remember that my editor is Neovim")
        turns = store.get_turns("s1")
        assert turns[0] == {
            "role": "user",
            "content": "remember that my editor is Neovim",
        }
        assert turns[1]["role"] == "assistant"
        assert "my editor is Neovim" in turns[1]["content"]


# ================================================================
# Part A: Kimi K2.x thinking toggle
# ================================================================


class TestThinkingToggleConfig:
    def test_default_is_unsupported(self):
        cfg = ProviderConfig(model_id="m", provider="p", api_key="k")
        assert cfg.supports_thinking_toggle is False

    def test_k27_presets_support_toggle(self):
        assert KIMI_K27_CODE.supports_thinking_toggle is True
        assert KIMI_K27_HIGHSPEED.supports_thinking_toggle is True

    def test_glm_preset_supports_toggle(self):
        # GLM-4.5+/5.2 on z.ai use thinking: {"type": "enabled"} (same
        # parameter family as Kimi K2.x), not reasoning_effort.
        assert GLM_52_CODE.supports_thinking_toggle is True

    def test_k3_and_deepseek_lack_toggle(self):
        # K3 uses reasoning_effort; DeepSeek uses reasoning_effort.
        assert KIMI_K3.supports_thinking_toggle is False
        assert DEEPSEEK_V4_PRO.supports_thinking_toggle is False

    def test_to_dict_exposes_field(self):
        assert "supports_thinking_toggle" in KIMI_K27_CODE.to_dict()


class TestAdapterThinkingToggle:
    async def test_thinking_enabled_passed_through(self):
        cfg = _plain_cfg(supports_thinking_toggle=True)
        adapter, completions = _make_adapter(cfg)
        async for _ in adapter.stream_completion("hi", thinking=True):
            pass
        assert completions.calls[0]["extra_body"] == {
            "thinking": {"type": "enabled"}
        }

    async def test_thinking_disabled_passed_through(self):
        cfg = _plain_cfg(supports_thinking_toggle=True)
        adapter, completions = _make_adapter(cfg)
        await adapter.chat_complete(prompt="hi", thinking=False)
        assert completions.calls[0]["extra_body"] == {
            "thinking": {"type": "disabled"}
        }

    async def test_thinking_absent_by_default(self):
        cfg = _plain_cfg(supports_thinking_toggle=True)
        adapter, completions = _make_adapter(cfg)
        await adapter.chat_complete(prompt="hi")
        assert "thinking" not in completions.calls[0].get("extra_body", {})

    async def test_thinking_rejected_when_unsupported(self):
        adapter, completions = _make_adapter(_plain_cfg())
        with pytest.raises(ValueError, match="does not support the thinking toggle"):
            await adapter.chat_complete(prompt="hi", thinking=True)
        assert completions.calls == []

    async def test_thinking_rejected_in_stream_when_unsupported(self):
        adapter, completions = _make_adapter(_plain_cfg())
        with pytest.raises(ValueError, match="does not support the thinking toggle"):
            async for _ in adapter.stream_completion("hi", thinking=False):
                pass
        assert completions.calls == []


class TestMeshThinkingToggle:
    async def test_thinking_rejected_for_unsupported_bypass_model(self):
        harness = SimpleNamespace(registry={"plain-model": _plain_cfg()})
        mesh = ProviderMesh(harness)
        with pytest.raises(ValueError, match="does not support the thinking toggle"):
            async for _ in mesh.query("hi", model_id="plain-model", thinking=True):
                pass


class TestAgentThinkingToggle:
    async def test_thinking_forwarded_to_adapter(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
            thinking=True,
        )
        async for _ in agent.run("think about this"):
            pass
        assert adapter.calls[0]["kwargs"].get("thinking") is True

    async def test_thinking_absent_by_default(self):
        adapter = StubChatAdapter()
        cfg = _vision_cfg(model_id="vision-model")
        agent = ReActAgent(
            _agent_harness("vision-model", cfg, adapter),
            tool_system=None,
            model_id="vision-model",
        )
        async for _ in agent.run("think about this"):
            pass
        assert "thinking" not in adapter.calls[0]["kwargs"]


class TestThinkingToggleWeb:
    def test_models_endpoint_exposes_toggle(self, client):
        resp = client.get("/api/models")
        models = {m["id"]: m for m in resp.get_json()["models"]}
        assert models["kimi-for-coding"]["supports_thinking_toggle"] is True
        assert models["k3"]["supports_thinking_toggle"] is False

    def test_thinking_rejected_on_unsupported_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "k3",
            "thinking": True,
        })
        assert resp.status_code == 400
        assert "does not support the thinking toggle" in resp.get_json()["error"]


# ================================================================
# Streaming reasoning visibility (delta.reasoning_content → SSE)
# ================================================================


def _make_reasoning_stream(chunks: list[SimpleNamespace]):
    """Build a fake streaming response from pre-built delta chunks."""

    class _Stream:
        def __aiter__(self):
            async def _gen():
                for c in chunks:
                    yield c

            return _gen()

    return _Stream()


def _delta_chunk(*, content=None, reasoning_content=None, reasoning_details=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=content,
                    reasoning_content=reasoning_content,
                    reasoning_details=reasoning_details,
                )
            )
        ]
    )


class _ReasoningCompletions(FakeCompletions):
    """FakeCompletions whose stream yields scripted reasoning chunks."""

    def __init__(self, chunks: list[SimpleNamespace]) -> None:
        super().__init__()
        self._chunks = chunks

    async def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return _make_reasoning_stream(self._chunks)
        return _make_complete_response()


class TestStreamingReasoningCapture:
    async def test_reasoning_deltas_go_to_callback_content_stays_stream(self):
        chunks = [
            _delta_chunk(reasoning_content="let me "),
            _delta_chunk(reasoning_content="think"),
            _delta_chunk(content="answer"),
        ]
        cfg = _plain_cfg()
        adapter = OpenAIAdapter(cfg)
        completions = _ReasoningCompletions(chunks)
        adapter._client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )

        reasoning: list[str] = []
        content = [
            c
            async for c in adapter.stream_completion(
                "hi", on_reasoning=reasoning.append
            )
        ]
        assert reasoning == ["let me ", "think"]
        assert content == ["answer"]

    async def test_minimax_reasoning_details_delta_joined(self):
        chunks = [
            _delta_chunk(
                reasoning_details=[
                    {"type": "reasoning.text", "text": "part one. "},
                    {"type": "reasoning.text", "text": "part two."},
                ]
            ),
            _delta_chunk(content="done"),
        ]
        cfg = _plain_cfg()
        adapter = OpenAIAdapter(cfg)
        completions = _ReasoningCompletions(chunks)
        adapter._client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )

        reasoning: list[str] = []
        content = [
            c
            async for c in adapter.stream_completion(
                "hi", on_reasoning=reasoning.append
            )
        ]
        assert reasoning == ["part one. part two."]
        assert content == ["done"]

    async def test_no_callback_stream_unchanged(self):
        chunks = [
            _delta_chunk(reasoning_content="thinking"),
            _delta_chunk(content="answer"),
        ]
        cfg = _plain_cfg()
        adapter = OpenAIAdapter(cfg)
        completions = _ReasoningCompletions(chunks)
        adapter._client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )

        content = [c async for c in adapter.stream_completion("hi")]
        assert content == ["answer"]


class StubReasoningStreamHarness(StubStreamHarness):
    """Direct-mode stub that fires on_reasoning before yielding content."""

    async def query_stream(self, prompt: str, *, model_id=None, **kwargs):
        self.calls.append({"prompt": prompt, "model_id": model_id, **kwargs})
        on_reasoning = kwargs.get("on_reasoning")
        if on_reasoning:
            on_reasoning("thinking step one. ")
            on_reasoning("step two.")
        yield "final answer"


class TestDirectStreamReasoningEvents:
    async def test_reasoning_events_emitted_before_content(self):
        harness = StubReasoningStreamHarness()
        events = [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                "think",
                model_id="kimi-for-coding",
                temperature=None,
                session_id=None,
            )
        ]
        reasoning_events = [e for e in events if '"reasoning"' in e]
        content_events = [e for e in events if '"content"' in e]
        assert len(reasoning_events) == 2
        assert "thinking step one. " in reasoning_events[0]
        assert "step two." in reasoning_events[1]
        assert len(content_events) == 1
        assert "final answer" in content_events[0]
        # Reasoning precedes content in emission order.
        assert events.index(reasoning_events[0]) < events.index(content_events[0])
        assert events.index(reasoning_events[1]) < events.index(content_events[0])
        assert any('"done"' in e for e in events)

    async def test_on_reasoning_kwarg_threaded_to_query_stream(self):
        harness = StubReasoningStreamHarness()
        async for _ in routes_module._direct_stream_async(
            harness,
            "think",
            model_id="kimi-for-coding",
            temperature=None,
            session_id=None,
        ):
            pass
        assert callable(harness.calls[0]["on_reasoning"])

    async def test_no_reasoning_no_events(self):
        harness = StubStreamHarness()
        events = [
            evt
            async for evt in routes_module._direct_stream_async(
                harness,
                "hi",
                model_id="k3",
                temperature=None,
                session_id=None,
            )
        ]
        assert not [e for e in events if '"reasoning"' in e]
        assert any('"content"' in e for e in events)


# ================================================================
# Thinking auto-enable interplay + graceful capability-400 retry
# ================================================================


def _toggleable_effort_cfg(**overrides) -> ProviderConfig:
    """GLM-like config: thinking toggle AND effort levels."""
    base = dict(
        model_id="glm-like",
        provider="glm",
        api_key_env="TEST_KEY",
        api_key="test",
        supports_thinking_toggle=True,
        supports_reasoning_effort=True,
        reasoning_efforts=["high", "max"],
    )
    base.update(overrides)
    return ProviderConfig(**base)


class TestThinkingAutoEnable:
    async def test_effort_auto_enables_thinking_when_unset(self):
        adapter, completions = _make_adapter(_toggleable_effort_cfg())
        await adapter.chat_complete(prompt="hi", reasoning_effort="high")
        assert completions.calls[0]["extra_body"] == {
            "thinking": {"type": "enabled"},
            "reasoning_effort": "high",
        }

    async def test_explicit_thinking_choice_wins(self):
        adapter, completions = _make_adapter(_toggleable_effort_cfg())
        await adapter.chat_complete(
            prompt="hi", reasoning_effort="max", thinking=False
        )
        assert completions.calls[0]["extra_body"] == {
            "thinking": {"type": "disabled"},
            "reasoning_effort": "max",
        }

    async def test_no_auto_enable_without_toggle_support(self):
        # DeepSeek-like: effort but no thinking toggle — no thinking key.
        adapter, completions = _make_adapter(_vision_cfg())
        await adapter.chat_complete(prompt="hi", reasoning_effort="max")
        assert completions.calls[0]["extra_body"] == {"reasoning_effort": "max"}

    async def test_no_effort_no_auto_thinking(self):
        adapter, completions = _make_adapter(_toggleable_effort_cfg())
        await adapter.chat_complete(prompt="hi")
        assert "extra_body" not in completions.calls[0]

    async def test_auto_enable_also_in_stream(self):
        adapter, completions = _make_adapter(_toggleable_effort_cfg())
        async for _ in adapter.stream_completion("hi", reasoning_effort="max"):
            pass
        assert completions.calls[0]["extra_body"] == {
            "thinking": {"type": "enabled"},
            "reasoning_effort": "max",
        }


class _Fake400(Exception):
    """Duck-typed stand-in for openai.BadRequestError."""

    status_code = 400


class _FlakyCompletions(FakeCompletions):
    """Fails create() with scripted errors, then succeeds."""

    def __init__(self, fail_messages: list[str]) -> None:
        super().__init__()
        self._fail = list(fail_messages)

    async def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        if self._fail:
            raise _Fake400(self._fail.pop(0))
        if kwargs.get("stream"):
            return _make_stream()
        return _make_complete_response()


def _make_flaky_adapter(cfg: ProviderConfig, fail_messages: list[str]):
    adapter = OpenAIAdapter(cfg)
    completions = _FlakyCompletions(fail_messages)
    adapter._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return adapter, completions


class TestGracefulCapabilityRetry:
    async def test_params_400_retried_stripped_with_notice(self):
        adapter, completions = _make_flaky_adapter(
            _toggleable_effort_cfg(),
            ["Error code: 400 - unknown parameter: 'reasoning_effort'"],
        )
        chunks = [
            c
            async for c in adapter.stream_completion(
                "hi", reasoning_effort="high"
            )
        ]
        assert len(completions.calls) == 2
        assert "extra_body" in completions.calls[0]
        assert "extra_body" not in completions.calls[1]
        assert chunks[0].startswith("[note: model rejected capability")
        assert chunks[1:] == ["chunk"]

    async def test_image_400_retried_without_images(self):
        adapter, completions = _make_flaky_adapter(
            _vision_cfg(),
            ["Error code: 400 - image input is not supported for this key"],
        )
        result = await adapter.chat_complete(
            prompt="describe", images=[PNG_DATA_URL]
        )
        assert len(completions.calls) == 2
        retry_messages = completions.calls[1]["messages"]
        user_msg = retry_messages[-1]
        assert user_msg["content"] == "describe"
        assert result["degraded"].startswith("model rejected image input")
        assert result["content"] == "ok"

    async def test_chat_complete_degraded_key_on_params_retry(self):
        adapter, completions = _make_flaky_adapter(
            _toggleable_effort_cfg(),
            ["400 - unsupported parameter 'thinking'"],
        )
        result = await adapter.chat_complete(prompt="hi", thinking=True)
        assert len(completions.calls) == 2
        assert result["degraded"].startswith(
            "model rejected capability parameter(s)"
        )

    async def test_non_capability_400_reraises(self):
        adapter, completions = _make_flaky_adapter(
            _vision_cfg(),
            ["Error code: 400 - invalid API key provided"],
        )
        with pytest.raises(_Fake400):
            await adapter.chat_complete(prompt="hi")
        assert len(completions.calls) == 1

    async def test_non_400_error_reraises(self):
        class _Fake500(Exception):
            status_code = 500

        class _Fail500(FakeCompletions):
            async def create(self, **kwargs: Any):
                self.calls.append(kwargs)
                raise _Fake500("server error")

        adapter = OpenAIAdapter(_vision_cfg())
        completions = _Fail500()
        adapter._client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )
        with pytest.raises(_Fake500):
            await adapter.chat_complete(prompt="hi")
        assert len(completions.calls) == 1

    async def test_double_failure_raises_clean_error(self):
        adapter, completions = _make_flaky_adapter(
            _toggleable_effort_cfg(),
            [
                "Error code: 400 - unknown parameter: 'thinking'",
                "Error code: 400 - still broken",
            ],
        )
        with pytest.raises(RuntimeError, match="rejected the request"):
            await adapter.chat_complete(prompt="hi", thinking=True)
        assert len(completions.calls) == 2


# ================================================================
# STT assist endpoint (/api/stt/assist)
# ================================================================


class _StubAssistMesh:
    """Provider-mesh stub for the dictation-assist route."""

    def __init__(self, text: str = "cleaned text", fail: bool = False):
        self._text = text
        self._fail = fail
        self.calls: list[dict] = []

    async def query_complete(self, prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if self._fail:
            raise RuntimeError("assist model unavailable (fake)")
        return SimpleNamespace(
            message=SimpleNamespace(content=self._text)
        )


class TestSttAssistRoute:
    """POST /api/stt/assist: cleanup, edit, fallback, disabled, validation."""

    @pytest.fixture
    def client(self, monkeypatch):
        import asyncio

        from model_harness.web import routes_stt

        app = Flask(__name__)
        app.secret_key = "test"
        register_routes(app)
        self.harness = StubWebHarness()
        self.harness.config = SimpleNamespace(
            stt_assist_enabled=True,
            stt_assist_model="deepseek-v4-flash",
        )
        self.mesh = _StubAssistMesh()
        self.harness.provider_mesh = self.mesh
        monkeypatch.setattr(routes_module, "get_harness", lambda: self.harness)
        # The real run() needs the background runtime loop; execute inline.
        monkeypatch.setattr(routes_stt, "run", lambda coro: asyncio.run(coro))
        return app.test_client()

    def test_cleanup_mode(self, client):
        resp = client.post("/api/stt/assist", json={
            "transcript": "uh born in hanoi no wait saigon",
        })
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "text": "cleaned text"}
        call = self.mesh.calls[0]
        assert call["model_id"] == "deepseek-v4-flash"
        assert call["prompt"] == "uh born in hanoi no wait saigon"
        assert "transcription cleaner" in call["system_prompt"]

    def test_edit_mode(self, client):
        resp = client.post("/api/stt/assist", json={
            "instruction": "make it shorter",
            "current_draft": "a very long draft indeed",
        })
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        call = self.mesh.calls[0]
        assert "make it shorter" in call["prompt"]
        assert "a very long draft indeed" in call["prompt"]
        assert "text editor" in call["system_prompt"]

    def test_model_unavailable_falls_back(self, client):
        self.mesh._fail = True
        resp = client.post("/api/stt/assist", json={
            "transcript": "raw dictated words",
        })
        assert resp.status_code == 200
        assert resp.get_json() == {
            "ok": False, "fallback": True, "text": "raw dictated words",
        }

    def test_no_mesh_falls_back(self, client):
        self.harness.provider_mesh = None
        resp = client.post("/api/stt/assist", json={
            "instruction": "shorten",
            "current_draft": "the draft",
        })
        assert resp.get_json() == {
            "ok": False, "fallback": True, "text": "the draft",
        }

    def test_disabled_config_returns_404(self, client):
        self.harness.config.stt_assist_enabled = False
        resp = client.post("/api/stt/assist", json={"transcript": "hi there"})
        assert resp.status_code == 404
        assert self.mesh.calls == []

    def test_validation_requires_input(self, client):
        assert client.post("/api/stt/assist", json={}).status_code == 400

    def test_validation_rejects_both_modes(self, client):
        resp = client.post("/api/stt/assist", json={
            "transcript": "words", "instruction": "shorten",
        })
        assert resp.status_code == 400
