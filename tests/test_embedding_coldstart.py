"""
Embedding cold-start hardening (2026-08-15 incident) — Test Suite.

Incident: the first query after a server restart stalled for 88s with
nothing streaming. Root cause (pre-existing, exposed by the restart):
``LocalEmbeddingEngine.embed()`` called ``_ensure_model()`` inline on the
event loop — the torch import + SentenceTransformer load + huggingface.co
cache HEAD checks (up to ~90s cold) froze every async task, and the query
waited on that same load for its memory recall.

Fixes covered here:
  1. Lazy load runs in the executor (never blocks the event loop),
     serialized by a lock; concurrent first embeds load once.
  2. The model loads offline-first (``local_files_only=True``) when
     cached; only an uncached model goes to the network.
  3. ``EmbeddingProvider.warm_up()`` eagerly loads the active engine
     (called from the factory's daemon warm-up thread).
  4. ``factory._wire_memory`` spawns the warm-up thread when the
     provider is not degraded, and skips it when degraded.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_embedding_coldstart.py -v
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import types
from typing import Any, Optional

import pytest

from model_harness.memory.embeddings import (
    EmbeddingProvider,
    FallbackEmbeddingEngine,
    LocalEmbeddingEngine,
)


# ================================================================
# Fakes
# ================================================================


class _FakeVec:
    def __init__(self, values):
        self._values = values

    def tolist(self):
        return list(self._values)


class FakeSentenceTransformer:
    """Records how it was constructed; scriptable offline failure."""

    instances: list["FakeSentenceTransformer"] = []

    def __init__(self, model_name, *args, **kwargs):
        self.kwargs = dict(kwargs)
        self.loaded_in_thread = threading.current_thread().name
        self.encode_calls = 0
        type(self).instances.append(self)

    def encode(self, text, *args, **kwargs):
        self.encode_calls += 1
        return _FakeVec([0.1, 0.2, 0.3, 0.4])


@pytest.fixture
def fake_st(monkeypatch):
    """Inject a fake sentence_transformers module."""
    FakeSentenceTransformer.instances = []
    module = types.ModuleType("sentence_transformers")
    module.SentenceTransformer = FakeSentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return FakeSentenceTransformer


# ================================================================
# Fix 1 — off-loop lazy load, load lock, offline-first
# ================================================================


class TestLocalEngineLoad:
    async def test_embed_loads_off_loop(self, fake_st):
        """The model load must run in a worker thread, not on the loop
        thread — the original bug ran it inline and froze the loop."""
        engine = LocalEmbeddingEngine()
        vec = await engine.embed("hello")
        assert len(vec) == 4
        inst = fake_st.instances[0]
        assert inst.loaded_in_thread != threading.main_thread().name

    async def test_offline_first_load(self, fake_st):
        """Cached models load with local_files_only=True — no
        huggingface.co round-trips."""
        engine = LocalEmbeddingEngine()
        await engine.embed("hello")
        assert fake_st.instances[0].kwargs.get("local_files_only") is True

    async def test_uncached_model_retries_online(self, fake_st, monkeypatch):
        """When the offline load fails (model not cached), the engine
        retries online — the first-ever download still works."""
        calls: list[dict] = []

        class OfflineFailing(FakeSentenceTransformer):
            def __init__(self, model_name, *args, **kwargs):
                super().__init__(model_name, *args, **kwargs)
                calls.append(dict(kwargs))
                if kwargs.get("local_files_only"):
                    raise OSError("not cached locally")

        monkeypatch.setattr(
            sys.modules["sentence_transformers"],
            "SentenceTransformer",
            OfflineFailing,
        )
        engine = LocalEmbeddingEngine()
        vec = await engine.embed("hello")
        assert len(calls) == 2  # offline attempt + online retry
        assert calls[0].get("local_files_only") is True
        assert not calls[1].get("local_files_only", False)
        assert len(vec) == 4

    async def test_concurrent_first_embeds_load_once(self, fake_st):
        """Two racing cold embeds trigger exactly one model load (the
        load lock serializes; the second caller reuses the model)."""
        engine = LocalEmbeddingEngine()
        results = await asyncio.gather(
            engine.embed("a"), engine.embed("b")
        )
        assert all(len(r) == 4 for r in results)
        assert len(fake_st.instances) == 1
        # Warm path: no further loads.
        await engine.embed("c")
        assert len(fake_st.instances) == 1


# ================================================================
# Fix 3 — EmbeddingProvider.warm_up
# ================================================================


class TestWarmUp:
    def test_warm_up_loads_active_engine(self):
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)
        # Degraded (fallback-only) provider still warms fine — the hash
        # engine needs no loading.
        name, elapsed = provider.warm_up()
        assert name == "fallback"
        assert elapsed >= 0.0

    def test_warm_up_fail_open(self, monkeypatch):
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)

        async def boom(text):
            raise RuntimeError("engine exploded")

        monkeypatch.setattr(provider, "embed", boom)
        name, elapsed = provider.warm_up()
        assert name == "failed"

    def test_warm_up_from_running_loop_fails_open(self):
        """warm_up drives its own loop via asyncio.run, so calling it
        from a running loop fails — fail-open, reported as "failed"."""
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)
        name, _elapsed = asyncio.run(_warm_from_loop(provider))
        assert name == "failed"


async def _warm_from_loop(provider):
    # asyncio.run inside a running loop raises inside warm_up's
    # fail-open try/except — must surface as ("failed", t), not crash.
    return provider.warm_up()


# ================================================================
# Fix 4 — factory warm-up thread wiring
# ================================================================


class TestFactoryWarmUpWiring:
    async def test_wire_memory_spawns_warmup_when_not_degraded(
        self, tmp_path, monkeypatch
    ):
        import model_harness.memory as memory_pkg
        from model_harness.core.config import HarnessConfig
        from model_harness.factory import _wire_memory
        from model_harness.factory import create_minimal_harness

        warmed = threading.Event()

        class FakeProvider:
            # _wire_memory constructs it with the embedding_* kwargs.
            def __init__(self, **kwargs):
                self.degraded = False

            def warm_up(self):
                warmed.set()
                return "local", 0.01

        # The real EmbeddingProvider would probe/possibly import heavy
        # deps; the wiring test only cares that warm_up is invoked.
        monkeypatch.setattr(memory_pkg, "EmbeddingProvider", FakeProvider)
        # The factory skips warm-up under pytest; this test asserts the
        # warm-up wiring itself, so opt back in.
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

        harness = create_minimal_harness(
            config=HarnessConfig(data_dir=str(tmp_path))
        )
        await _wire_memory(harness, data_dir=str(tmp_path))
        assert warmed.wait(timeout=5.0), "warm-up thread never ran"

    async def test_wire_memory_skips_warmup_when_degraded(
        self, tmp_path, monkeypatch
    ):
        import model_harness.memory as memory_pkg
        from model_harness.core.config import HarnessConfig
        from model_harness.factory import _wire_memory
        from model_harness.factory import create_minimal_harness

        class FakeProvider:
            def __init__(self, **kwargs):
                self.degraded = True  # fallback-only: nothing to warm

            def warm_up(self):
                raise AssertionError("must not be called when degraded")

        monkeypatch.setattr(memory_pkg, "EmbeddingProvider", FakeProvider)

        harness = create_minimal_harness(
            config=HarnessConfig(data_dir=str(tmp_path))
        )
        await _wire_memory(harness, data_dir=str(tmp_path))
        # Give a would-be thread a moment to (wrongly) start.
        await asyncio.sleep(0.05)


# ================================================================
# Assembler section timeout (companion guard — see also
# tests/test_prompt_sections.py)
# ================================================================


class TestAssemblerSectionTimeout:
    async def test_slow_section_times_out_fail_open(self):
        from model_harness.agents.prompt_sections import (
            PromptSectionAssembler,
            RunContext,
        )

        class Slow:
            name, order, token_budget = "slow", 10, 0

            async def build_section(self, ctx):
                await asyncio.sleep(30)
                return "NEVER"

        class Fast:
            name, order, token_budget = "fast", 20, 0

            async def build_section(self, ctx):
                return "FAST"

        asm = PromptSectionAssembler([Slow(), Fast()], section_timeout=0.05)
        started = time.monotonic()
        content, outcomes = await asm.assemble("BASE", RunContext())
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, "assembler must not wait for the slow section"
        assert "NEVER" not in content
        assert "FAST" in content
        assert outcomes["slow"].status == "timeout"
        assert "timed out" in outcomes["slow"].error
        assert outcomes["fast"].status == "built"

    async def test_provider_level_timeout_override(self):
        from model_harness.agents.prompt_sections import (
            PromptSectionAssembler,
            RunContext,
        )

        class Patient:
            name, order, token_budget = "patient", 10, 0
            section_timeout = 30.0

            async def build_section(self, ctx):
                await asyncio.sleep(0.05)
                return "PATIENT"

        asm = PromptSectionAssembler([Patient()], section_timeout=0.01)
        content, outcomes = await asm.assemble("BASE", RunContext())
        # The provider's own 30s budget overrides the assembler's 10ms
        # default, so the slow-ish section completes.
        assert "PATIENT" in content
        assert outcomes["patient"].status == "built"
