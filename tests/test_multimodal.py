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
    DEEPSEEK_V4_PRO,
    GLM_52_CODE,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    KIMI_K3,
    MINIMAX_M3,
    QWEN_37_MAX,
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
def client(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "test"
    register_routes(app)
    harness = StubWebHarness()
    monkeypatch.setattr(routes_module, "get_harness", lambda: harness)
    return app.test_client()


class TestModelsEndpoint:
    def test_models_expose_reasoning_fields(self, client):
        resp = client.get("/api/models")
        assert resp.status_code == 200
        models = {m["id"]: m for m in resp.get_json()["models"]}
        k3 = models["kimi-k3"]
        assert k3["supports_reasoning_effort"] is True
        assert k3["reasoning_efforts"] == ["low", "high", "max"]
        assert k3["supports_vision"] is True
        k27 = models["kimi-k2.7-code"]
        assert k27["supports_reasoning_effort"] is False
        assert k27["reasoning_efforts"] == []


class TestQueryValidation:
    def test_images_rejected_on_non_vision_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "kimi-k2.7-code",
            "images": [PNG_DATA_URL],
        })
        assert resp.status_code == 400
        assert "does not support image input" in resp.get_json()["error"]

    def test_too_many_images_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "kimi-k3",
            "images": [PNG_DATA_URL] * 5,
        })
        assert resp.status_code == 400
        assert "At most 4 images" in resp.get_json()["error"]

    def test_oversized_image_payload_rejected(self, client):
        big = "data:image/png;base64," + ("A" * (10 * 1024 * 1024))
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "kimi-k3",
            "images": [big],
        })
        assert resp.status_code == 400
        assert "too large" in resp.get_json()["error"]

    def test_reasoning_effort_rejected_on_unsupported_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "kimi-k2.7-code",
            "reasoning_effort": "max",
        })
        assert resp.status_code == 400
        assert "does not support reasoning_effort" in resp.get_json()["error"]

    def test_reasoning_effort_invalid_value_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "kimi-k3",
            "reasoning_effort": "medium",  # kimi-k3 allows only low/high/max
        })
        assert resp.status_code == 400
        assert "invalid reasoning_effort" in resp.get_json()["error"]

    def test_non_list_images_rejected(self, client):
        resp = client.post("/api/query", json={
            "prompt": "describe",
            "model": "kimi-k3",
            "images": "not-a-list",
        })
        assert resp.status_code == 400


class StubStreamHarness:
    """Harness stub for the direct-mode streaming path."""

    def __init__(self) -> None:
        self.provider_mesh = SimpleNamespace(
            _last_usage={}, _last_cost=0.0, _last_successful_model="kimi-k3"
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
                model_id="kimi-k3",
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
        assert models["kimi-k2.7-code"]["supports_thinking_toggle"] is True
        assert models["kimi-k3"]["supports_thinking_toggle"] is False

    def test_thinking_rejected_on_unsupported_model(self, client):
        resp = client.post("/api/query", json={
            "prompt": "think",
            "model": "kimi-k3",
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
                model_id="kimi-k2.7-code",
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
            model_id="kimi-k2.7-code",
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
                model_id="kimi-k3",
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
