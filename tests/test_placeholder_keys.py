"""Regression tests: placeholder API keys and non-retryable auth errors.

Covers two routing gaps:
  - Template placeholder keys ("sk-your-...", "your-zhipu-...") counted as
    "set", so the mesh routed to providers that could only ever 401.
    Placeholders are now treated as unset everywhere (config resolution,
    mesh candidate filtering, CLI doctor/models output).
  - HTTP 401/403 failures were retried with exponential backoff (3x per
    model) even though the same key can never succeed on retry. They now
    short-circuit straight to the next model in the fallback chain.

Run:
    pytest tests/test_placeholder_keys.py -v --tb=short
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, AsyncIterator, Optional

import pytest

from model_harness.core.config import (
    ProviderConfig,
    is_placeholder_api_key,
)
from model_harness.mesh.dtos import MeshConfig
from model_harness.mesh.mesh import (
    AllProvidersExhaustedError,
    ProviderMesh,
    _is_non_retryable,
)

from tests.test_phase1 import (
    MockAdapter,
    MockHarness,
    collect_chunks,
    fast_mesh_config,
    make_config,
)


# ================================================================
# Helpers
# ================================================================


class _HttpError(Exception):
    """Provider-style error carrying an HTTP status, like openai's
    APIStatusError."""

    def __init__(self, status_code: int, message: str = "provider error"):
        super().__init__(message)
        self.status_code = status_code


class _FailingAdapter(MockAdapter):
    """Mock adapter that raises a specific exception on every call."""

    def __init__(self, exc: Exception):
        super().__init__()
        self.exc = exc

    async def stream_completion(
        self, prompt: str, **kwargs: Any
    ) -> AsyncIterator[str]:
        self.call_count += 1
        raise self.exc
        yield  # pragma: no cover — keep this an async generator


def _make_mesh(models, adapter_map, **mesh_overrides) -> ProviderMesh:
    config = fast_mesh_config(max_retries=3, **mesh_overrides)
    harness = MockHarness(models)
    mesh = ProviderMesh(harness, config=config)
    mesh._get_adapter = lambda model_id: adapter_map[model_id]
    return mesh


# ================================================================
# is_placeholder_api_key
# ================================================================


@pytest.mark.parametrize(
    "value",
    [
        "sk-your-kimi-key",
        "sk-your-api-key-here",
        "your-zhipu-ai-key",
        "YOUR_API_KEY",
        "placeholder",
        "changeme",
        "sk-...",
        "sk-…",
        "xxxxx",
    ],
)
def test_placeholder_values_detected(value: str):
    assert is_placeholder_api_key(value)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "sk-980f1c2a3b4c5d6e7f8a9b0c1d2e3f4a",  # real DeepSeek-style key
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",  # MiniMax JWT
        "AIzaSyD4iL7kQz9-real-gemini-key-123456",
    ],
)
def test_real_and_missing_keys_not_flagged(value: Optional[str]):
    assert not is_placeholder_api_key(value)


# ================================================================
# ProviderConfig key resolution
# ================================================================


def test_get_api_key_treats_placeholder_as_unset(monkeypatch):
    monkeypatch.setenv("PH_TEST_KEY", "sk-your-test-key")
    cfg = replace(make_config("m"), api_key_env="PH_TEST_KEY")

    assert cfg.get_api_key() is None
    assert not cfg.has_api_key()
    assert cfg.key_is_placeholder()


def test_get_api_key_returns_real_key(monkeypatch):
    monkeypatch.setenv("PH_TEST_KEY", "sk-980f1c2a3b4c5d6e7f8a9b0c1d2e3f4a")
    cfg = replace(make_config("m"), api_key_env="PH_TEST_KEY")

    assert cfg.get_api_key() == "sk-980f1c2a3b4c5d6e7f8a9b0c1d2e3f4a"
    assert cfg.has_api_key()
    assert not cfg.key_is_placeholder()


def test_missing_key_is_not_a_placeholder(monkeypatch):
    monkeypatch.delenv("PH_TEST_KEY", raising=False)
    cfg = replace(make_config("m"), api_key_env="PH_TEST_KEY")

    assert cfg.get_api_key() is None
    assert not cfg.key_is_placeholder()  # missing ≠ placeholder (BYOK may supply it)


# ================================================================
# Mesh routing skips placeholder-keyed models
# ================================================================


@pytest.mark.asyncio
async def test_mesh_skips_placeholder_keyed_models(monkeypatch):
    """A placeholder-keyed model must not be routed to, even at higher
    priority — it can only ever 401."""
    monkeypatch.setenv("PH_KEY_A", "sk-your-key-a")
    monkeypatch.setenv("PH_KEY_B", "sk-real-key-b-123456")
    a = replace(make_config("A", priority=1), api_key_env="PH_KEY_A")
    b = replace(make_config("B", priority=2), api_key_env="PH_KEY_B")
    adapter_a = MockAdapter(response_text="A response")
    adapter_b = MockAdapter(response_text="B response")
    mesh = _make_mesh([a, b], {"A": adapter_a, "B": adapter_b})

    chunks = await collect_chunks(
        mesh.query("test prompt", strategy="first_available")
    )

    assert "B response" in "".join(chunks)
    assert adapter_a.call_count == 0


@pytest.mark.asyncio
async def test_mesh_all_placeholder_keys_raises(monkeypatch):
    monkeypatch.setenv("PH_KEY_A", "sk-your-key-a")
    a = replace(make_config("A"), api_key_env="PH_KEY_A")
    mesh = _make_mesh([a], {"A": MockAdapter()})

    with pytest.raises(ValueError, match="placeholder API keys"):
        await collect_chunks(mesh.query("test prompt", strategy="first_available"))


@pytest.mark.asyncio
async def test_mesh_keeps_models_with_no_key_configured(monkeypatch):
    """A model with no key in env is NOT filtered — a BYOK override may
    supply the key per-request."""
    monkeypatch.delenv("PH_KEY_A", raising=False)
    a = replace(make_config("A"), api_key_env="PH_KEY_A")
    mesh = _make_mesh([a], {"A": MockAdapter(response_text="A response")})

    chunks = await collect_chunks(
        mesh.query("test prompt", strategy="first_available")
    )

    assert "A response" in "".join(chunks)


# ================================================================
# Non-retryable auth errors (401/403)
# ================================================================


def test_is_non_retryable_status_detection():
    assert _is_non_retryable(_HttpError(401))
    assert _is_non_retryable(_HttpError(403))
    assert not _is_non_retryable(_HttpError(500))
    assert not _is_non_retryable(_HttpError(429))
    assert not _is_non_retryable(ConnectionError("boom"))


def test_is_non_retryable_walks_cause_chain():
    """Adapters wrap provider errors (e.g. RuntimeError from the
    capability-strip retry) — the status must still be found."""
    wrapped = RuntimeError("model rejected the request")
    wrapped.__cause__ = _HttpError(401)
    assert _is_non_retryable(wrapped)


@pytest.mark.asyncio
async def test_auth_error_skips_retries_without_failing_over(monkeypatch):
    """401: try the model ONCE, then surface the broken credential."""
    monkeypatch.setenv("PH_KEY_A", "sk-real-a")
    monkeypatch.setenv("PH_KEY_B", "sk-real-b")
    a = replace(make_config("A", priority=1), api_key_env="PH_KEY_A")
    b = replace(make_config("B", priority=2), api_key_env="PH_KEY_B")
    adapter_a = _FailingAdapter(_HttpError(401, "invalid api key"))
    adapter_b = MockAdapter(response_text="B response")
    mesh = _make_mesh([a, b], {"A": adapter_a, "B": adapter_b})

    with pytest.raises(_HttpError):
        await collect_chunks(mesh.query("test prompt", strategy="first_available"))

    assert adapter_a.call_count == 1  # NOT max_retries (3)
    assert adapter_b.call_count == 0


@pytest.mark.asyncio
async def test_wrapped_auth_error_skips_retries(monkeypatch):
    monkeypatch.setenv("PH_KEY_A", "sk-real-a")
    a = replace(make_config("A"), api_key_env="PH_KEY_A")
    wrapped = RuntimeError("model rejected the request")
    wrapped.__cause__ = _HttpError(403, "forbidden")
    adapter_a = _FailingAdapter(wrapped)
    mesh = _make_mesh([a], {"A": adapter_a})

    with pytest.raises(RuntimeError, match="model rejected the request"):
        await collect_chunks(mesh.query("test prompt", strategy="first_available"))

    assert adapter_a.call_count == 1


@pytest.mark.asyncio
async def test_retryable_error_still_uses_backoff(monkeypatch):
    """A transient 429 must still exhaust max_retries before fallback."""
    monkeypatch.setenv("PH_KEY_A", "sk-real-a")
    monkeypatch.setenv("PH_KEY_B", "sk-real-b")
    a = replace(make_config("A", priority=1), api_key_env="PH_KEY_A")
    b = replace(make_config("B", priority=2), api_key_env="PH_KEY_B")
    adapter_a = _FailingAdapter(_HttpError(429, "rate limited"))
    adapter_b = MockAdapter(response_text="B response")
    mesh = _make_mesh([a, b], {"A": adapter_a, "B": adapter_b})

    chunks = await collect_chunks(
        mesh.query("test prompt", strategy="first_available")
    )

    assert "B response" in "".join(chunks)
    assert adapter_a.call_count == 3  # max_retries honored
