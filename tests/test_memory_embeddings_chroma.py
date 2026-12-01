"""
Memory embeddings health + ChromaDB LTM backend tests (M3/M4/M5, P2).

Covers:
  - Degraded-mode detection: WARNING + ``degraded`` flag when only the
    hash-based FallbackEmbeddingEngine is available (M3/M5).
  - Zero-vector exclusion: items whose embedding fails are stored WITHOUT
    a vector and excluded from vector search (M4).
  - ChromaDB LTM backend: skipped cleanly when chromadb is not importable;
    ANN search, metadata filtering, consolidation, and JSON re-sync when
    it is (P2). Chroma tests are guarded with ``pytest.importorskip``.
  - MTM semantic-search candidate pre-filter (SQL LIMIT + NOT NULL).

Everything is offline: embedders are deterministic fakes.
"""

from __future__ import annotations

import logging
import math
import sys
import zlib

import pytest

from model_harness.memory import (
    EmbeddingProvider,
    LTMStore,
    MemoryItem,
    MemoryManager,
    MemoryQuery,
    MTMStore,
    STMStore,
)
from model_harness.memory.embeddings import FallbackEmbeddingEngine


# ------------------------------------------------------------------ #
# Fakes
# ------------------------------------------------------------------ #

class _FakeEmbedder:
    """Deterministic bag-of-words embedder (offline stand-in).

    Similar texts share hash buckets → high cosine similarity, so ranking
    assertions are meaningful without any model download.

    The bucket hash is **crc32, not the builtin ``hash()``**: string hashing is
    randomized per process (``PYTHONHASHSEED``), so ``hash(word) % dim`` put the
    words in different buckets on every run. That made the similarity between
    an unrelated query and a stored item vary (measured 0.0–0.41 against the
    0.30 cutoff), which flaked ``TestMinSimilarityCutoff`` — most visibly on CI,
    where each matrix leg is a fresh interpreter (~2 chances to lose per push)
    while a local session got one roll of the dice.
    """

    name = "fake"
    active_provider = "fake"
    degraded = False

    def __init__(self, dim: int = 64, fail_on: str | None = None):
        self.dim = dim
        self._fail_on = fail_on

    async def embed(self, text: str) -> list[float]:
        if self._fail_on and self._fail_on in text:
            raise RuntimeError("embed failed (fake)")
        vec = [0.0] * self.dim
        for word in text.lower().split():
            vec[zlib.crc32(word.encode("utf-8")) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class _FailingEmbedder(_FakeEmbedder):
    """Embedder that always fails (simulates an unavailable backend)."""

    async def embed(self, text: str) -> list[float]:
        raise RuntimeError("embed failed (fake)")


# ------------------------------------------------------------------ #
# Degraded mode (M3/M5)
# ------------------------------------------------------------------ #

class TestDegradedMode:
    """Fail-loudly behaviour when only the hash fallback is available."""

    def test_fallback_only_provider_is_degraded(self):
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)
        assert provider.degraded is True
        assert provider.active_provider == "fallback"

    def test_degraded_warning_logged_at_init(self, caplog):
        with caplog.at_level(
            logging.WARNING, logger="model_harness.memory.embeddings"
        ):
            EmbeddingProvider(prefer_local=False, prefer_remote=False)
        assert any(
            "DEGRADED" in record.message for record in caplog.records
        )

    def test_remote_provider_is_not_degraded(self):
        provider = EmbeddingProvider(
            prefer_local=False, remote_api_key="test-key"
        )
        assert provider.degraded is False
        assert provider.active_provider == "remote"

    def test_local_registered_only_when_importable(self, monkeypatch):
        # Simulate sentence-transformers being installed
        import model_harness.memory.embeddings as emb_mod

        monkeypatch.setattr(
            emb_mod, "find_spec", lambda name: object()
        )
        provider = EmbeddingProvider(prefer_remote=False)
        assert provider.degraded is False
        assert provider.active_provider == "local"

    async def test_stats_expose_degraded_flag_no_embedder(self, tmp_path):
        manager = MemoryManager(
            stm=STMStore(),
            mtm=MTMStore(
                db_path=str(tmp_path / "mtm.db"), embedding_provider=None
            ),
            ltm=LTMStore(storage_path=str(tmp_path / "ltm"), harness=None),
        )
        stats = await manager.stats()
        assert stats["embedding_degraded"] is True
        assert stats["embedding_provider"] == "none"
        assert stats["ltm_vector_backend"] == "memory"

    async def test_stats_expose_degraded_flag_fallback_embedder(self, tmp_path):
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)
        manager = MemoryManager(
            stm=STMStore(),
            mtm=MTMStore(
                db_path=str(tmp_path / "mtm.db"), embedding_provider=provider
            ),
            ltm=LTMStore(
                storage_path=str(tmp_path / "ltm"),
                embedding_provider=provider,
            ),
        )
        try:
            stats = await manager.stats()
            assert stats["embedding_degraded"] is True
            assert stats["embedding_provider"] == "fallback"
        finally:
            manager.ltm.close()

    async def test_stats_not_degraded_with_real_embedder(self, tmp_path):
        manager = MemoryManager(
            stm=STMStore(),
            mtm=MTMStore(
                db_path=str(tmp_path / "mtm.db"),
                embedding_provider=_FakeEmbedder(),
            ),
            ltm=LTMStore(
                storage_path=str(tmp_path / "ltm"),
                embedding_provider=_FakeEmbedder(),
            ),
        )
        try:
            stats = await manager.stats()
            assert stats["embedding_degraded"] is False
        finally:
            manager.ltm.close()


# ------------------------------------------------------------------ #
# Zero-vector exclusion (M4)
# ------------------------------------------------------------------ #

class TestZeroVectorExclusion:
    """Items that fail embedding must not pollute the vector index."""

    async def test_failed_embedding_stored_without_vector(self, tmp_path):
        store = LTMStore(
            storage_path=str(tmp_path),
            embedding_provider=_FailingEmbedder(),
        )
        await store.write(MemoryItem(id="no-vec", content="unembeddable item"))

        item = await store.read("no-vec")
        assert item is not None
        # No silent [0.0] * dim placeholder
        assert item.embedding is None
        assert "no-vec" not in store._indices

    async def test_unembedded_item_excluded_from_vector_search(self, tmp_path):
        store = LTMStore(
            storage_path=str(tmp_path),
            embedding_provider=_FakeEmbedder(fail_on="BROKEN"),
        )
        await store.write(MemoryItem(id="bad", content="BROKEN payload zzz"))
        await store.write(MemoryItem(id="good", content="database connection"))

        # Semantic search: the unembedded item is not a candidate even
        # though its content shares no similarity — it must not appear.
        results = await store.search(MemoryQuery(text="database", top_k=5))
        ids = [r.id for r in results]
        assert "good" in ids
        assert "bad" not in ids

        # Keyword fallback (no embedding on the item) can still find it.
        store_no_embedder = LTMStore(
            storage_path=str(tmp_path / "kw"), harness=None
        )
        await store_no_embedder.write(
            MemoryItem(id="bad2", content="BROKEN payload zzz")
        )
        results = await store_no_embedder.search(
            MemoryQuery(text="BROKEN", top_k=5)
        )
        assert [r.id for r in results] == ["bad2"]

    async def test_unembedded_item_persists_without_vector(self, tmp_path):
        path = str(tmp_path)
        store = LTMStore(
            storage_path=path, embedding_provider=_FailingEmbedder()
        )
        await store.write(MemoryItem(id="nv", content="stored raw"))

        # Re-open from disk: still no vector, still no index entry
        store2 = LTMStore(storage_path=path, harness=None)
        item = await store2.read("nv")
        assert item is not None
        assert item.embedding is None
        assert "nv" not in store2._indices


# ------------------------------------------------------------------ #
# ChromaDB absent → clean fallback (P2)
# ------------------------------------------------------------------ #

class TestChromaAbsent:
    """When chromadb is not importable the store falls back cleanly."""

    async def test_memory_backend_when_chromadb_missing(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(sys.modules, "chromadb", None)
        store = LTMStore(
            storage_path=str(tmp_path),
            embedding_provider=_FakeEmbedder(),
            use_vector_db=True,
        )
        assert store.vector_backend == "memory"

        await store.write(MemoryItem(id="a", content="alpha beta gamma"))
        await store.write(MemoryItem(id="b", content="delta epsilon zeta"))

        # In-memory cosine scan still ranks the similar item first
        results = await store.search(MemoryQuery(text="alpha beta", top_k=2))
        assert results[0].id == "a"

    async def test_consolidate_scan_when_chromadb_missing(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(sys.modules, "chromadb", None)
        store = LTMStore(
            storage_path=str(tmp_path),
            embedding_provider=_FakeEmbedder(),
            use_vector_db=True,
        )
        await store.write(MemoryItem(id="d1", content="duplicate entry text"))
        await store.write(MemoryItem(id="d2", content="duplicate entry text"))

        result = await store.consolidate(similarity_threshold=0.99)
        assert result["merged"] >= 1
        assert store.count == 1

    def test_vector_db_disabled_explicitly(self, tmp_path):
        store = LTMStore(
            storage_path=str(tmp_path),
            embedding_provider=_FakeEmbedder(),
            use_vector_db=False,
        )
        assert store.vector_backend == "memory"

    def test_vector_db_inactive_without_embedder(self, tmp_path):
        # No embedder → no vectors → the index is never opened
        store = LTMStore(storage_path=str(tmp_path), harness=None)
        assert store.vector_backend == "memory"
        assert not (tmp_path / "chroma").exists()


# ------------------------------------------------------------------ #
# ChromaDB present → ANN backend (P2)
# ------------------------------------------------------------------ #

class TestChromaBackend:
    """Chroma-backed search/consolidation (skipped without chromadb)."""

    @pytest.fixture
    def store(self, tmp_path):
        pytest.importorskip("chromadb")
        s = LTMStore(
            storage_path=str(tmp_path / "ltm"),
            embedding_provider=_FakeEmbedder(),
        )
        yield s
        s.close()

    async def test_chroma_backend_active(self, store):
        assert store.vector_backend == "chroma"

    async def test_semantic_search_via_chroma(self, store):
        await store.write(
            MemoryItem(id="a", content="database connection timeout error")
        )
        await store.write(
            MemoryItem(id="b", content="cooking pasta recipe tomato")
        )

        results = await store.search(
            MemoryQuery(text="database connection", top_k=2)
        )
        assert results
        assert results[0].id == "a"

    async def test_chroma_metadata_filters(self, store):
        await store.write(
            MemoryItem(id="a", content="database connection", agent_id="A")
        )
        await store.write(
            MemoryItem(id="b", content="database connection", agent_id="B")
        )

        results = await store.search(
            MemoryQuery(text="database connection", top_k=5, agent_id="B")
        )
        assert [r.id for r in results] == ["b"]

    async def test_unembedded_item_not_in_chroma_index(self, tmp_path):
        pytest.importorskip("chromadb")
        store = LTMStore(
            storage_path=str(tmp_path / "ltm"),
            embedding_provider=_FakeEmbedder(fail_on="BROKEN"),
        )
        try:
            await store.write(MemoryItem(id="bad", content="BROKEN entry"))
            await store.write(
                MemoryItem(id="good", content="ordinary entry")
            )
            assert store.vector_backend == "chroma"

            results = await store.search(
                MemoryQuery(text="entry", top_k=5)
            )
            ids = [r.id for r in results]
            assert "good" in ids
            assert "bad" not in ids
        finally:
            store.close()

    async def test_consolidate_via_chroma(self, store):
        await store.write(MemoryItem(id="d1", content="duplicate entry text"))
        await store.write(MemoryItem(id="d2", content="duplicate entry text"))
        await store.write(MemoryItem(id="u1", content="something unique here"))

        assert store.vector_backend == "chroma"
        result = await store.consolidate(similarity_threshold=0.99)
        assert result["merged"] >= 1
        assert store.count == 2
        # The survivor keeps the content; the duplicate is gone from Chroma
        results = await store.search(
            MemoryQuery(text="duplicate entry", top_k=5)
        )
        ids = [r.id for r in results]
        assert "d2" not in ids
        assert "d1" in ids

    async def test_chroma_index_resyncs_from_json(self, tmp_path):
        pytest.importorskip("chromadb")
        path = str(tmp_path / "ltm")
        store = LTMStore(
            storage_path=path, embedding_provider=_FakeEmbedder()
        )
        await store.write(
            MemoryItem(id="r1", content="persistent vector entry")
        )
        store.close()

        # Re-open: JSON files are canonical; Chroma re-syncs the vectors
        store2 = LTMStore(
            storage_path=path, embedding_provider=_FakeEmbedder()
        )
        try:
            assert store2.vector_backend == "chroma"
            results = await store2.search(
                MemoryQuery(text="persistent vector", top_k=2)
            )
            assert [r.id for r in results] == ["r1"]
        finally:
            store2.close()


# ------------------------------------------------------------------ #
# MTM semantic-search candidate pre-filter
# ------------------------------------------------------------------ #

class TestMTMCandidateLimit:
    """Semantic search must not load the whole matching row set."""

    async def test_candidate_limit_bounds_scored_rows(self, tmp_path):
        store = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=_FakeEmbedder(),
            semantic_candidate_limit=3,
        )
        for i in range(10):
            await store.write(
                MemoryItem(id=f"m-{i:02d}", content=f"shared topic entry {i}")
            )

        results = await store.search(
            MemoryQuery(text="shared topic", top_k=10)
        )
        # Only the 3 most recent candidates are ever scored
        assert len(results) <= 3
        recent = {"m-09", "m-08", "m-07"}
        assert {r.id for r in results} <= recent

    async def test_rows_without_embedding_excluded(self, tmp_path):
        store = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=_FakeEmbedder(fail_on="BROKEN"),
        )
        await store.write(MemoryItem(id="bad", content="BROKEN database"))
        await store.write(MemoryItem(id="good", content="database schema"))

        results = await store.search(MemoryQuery(text="database", top_k=5))
        ids = [r.id for r in results]
        assert "good" in ids
        assert "bad" not in ids

    async def test_default_limit_unchanged_behaviour(self, tmp_path):
        store = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=_FakeEmbedder(),
        )
        for i in range(5):
            await store.write(
                MemoryItem(id=f"n-{i}", content=f"common words entry {i}")
            )
        results = await store.search(MemoryQuery(text="common words", top_k=5))
        assert len(results) == 5


# ------------------------------------------------------------------ #
# Runtime degrade: warn once, don't retry failed engines
# ------------------------------------------------------------------ #

class _BrokenEngine(FallbackEmbeddingEngine):
    """Real-engine stand-in that always fails at runtime."""

    def __init__(self):
        super().__init__(dim=8)
        self.calls = 0

    async def embed(self, text: str) -> list[float]:
        self.calls += 1
        raise RuntimeError("backend unavailable (fake)")


class TestRuntimeDegrade:
    """A real engine failing at runtime degrades loudly, once."""

    def _provider_with_broken_engine(self):
        provider = EmbeddingProvider(prefer_local=False, prefer_remote=False)
        engine = _BrokenEngine()
        provider._providers.insert(0, ("broken", engine))
        return provider, engine

    async def test_degrade_to_fallback_warns_once(self, caplog):
        provider, _ = self._provider_with_broken_engine()
        with caplog.at_level(
            logging.WARNING, logger="model_harness.memory.embeddings"
        ):
            await provider.embed("first")
            await provider.embed("second")
        warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING
            and "All real embedding engines failed" in r.message
        ]
        assert len(warnings) == 1
        assert provider.active_provider == "fallback"
        assert provider.degraded is True

    async def test_failed_engine_is_not_retried_per_call(self):
        provider, engine = self._provider_with_broken_engine()
        await provider.embed("one")
        await provider.embed("two")
        await provider.embed("three")
        assert engine.calls == 1


# ------------------------------------------------------------------ #
# Minimum similarity cutoff (semantic search)
# ------------------------------------------------------------------ #

class TestMinSimilarityCutoff:
    """Unrelated queries must return no memories, not low-scoring noise."""

    def test_fake_embedder_is_stable_across_processes(self):
        """The stand-in embedder must not depend on the per-process hash seed.

        Regression guard for the CI flake: ``hash(word) % dim`` placed words in
        different buckets in every interpreter, so the unrelated-query
        similarity wandered across the 0.30 cutoff and
        ``test_mtm/ltm_drops_low_similarity_hits`` failed on roughly a tenth of
        runs — twice per push, because CI runs two fresh interpreters.
        """
        import json
        import os
        import subprocess
        from pathlib import Path

        module = Path(__file__).resolve()
        root = module.parent.parent
        code = (
            "import asyncio, importlib.util, json\n"
            f"spec = importlib.util.spec_from_file_location('t', r'{module}')\n"
            "m = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\n"
            "print(json.dumps(asyncio.run(m._FakeEmbedder().embed("
            "'apple banana fruit'))))\n"
        )
        vectors = set()
        for seed in ("1", "2", "12345"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            proc = subprocess.run(
                [sys.executable, "-c", code], cwd=str(root), env=env,
                capture_output=True, text=True, timeout=120,
            )
            assert proc.returncode == 0, proc.stderr[-400:]
            vectors.add(proc.stdout.strip())
        assert len(vectors) == 1, f"embedder varies with PYTHONHASHSEED: {vectors}"

    async def test_mtm_drops_low_similarity_hits(self, tmp_path):
        store = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=_FakeEmbedder(),
        )
        await store.write(MemoryItem(id="rel", content="apple banana fruit"))

        # Unrelated query: no shared terms → below the cutoff → empty
        assert await store.search(
            MemoryQuery(text="xyzzy plugh", top_k=5)
        ) == []
        # Related query still ranks
        hits = await store.search(MemoryQuery(text="banana apple", top_k=5))
        assert [h.id for h in hits] == ["rel"]

    async def test_ltm_scan_drops_low_similarity_hits(self, tmp_path):
        store = LTMStore(
            storage_path=str(tmp_path / "ltm"),
            embedding_provider=_FakeEmbedder(),
            use_vector_db=False,
        )
        await store.write(MemoryItem(id="rel", content="apple banana fruit"))

        assert await store.search(
            MemoryQuery(text="xyzzy plugh", top_k=5)
        ) == []
        hits = await store.search(MemoryQuery(text="banana apple", top_k=5))
        assert [h.id for h in hits] == ["rel"]

    async def test_ltm_chroma_drops_low_similarity_hits(self, tmp_path):
        pytest.importorskip("chromadb")
        store = LTMStore(
            storage_path=str(tmp_path / "ltm"),
            embedding_provider=_FakeEmbedder(),
        )
        try:
            assert store.vector_backend == "chroma"
            await store.write(
                MemoryItem(id="rel", content="apple banana fruit")
            )
            # Chroma returns nearest neighbours even when unrelated; the
            # cutoff (similarity = 1 - cosine distance) must drop them.
            assert await store.search(
                MemoryQuery(text="xyzzy plugh", top_k=5)
            ) == []
            hits = await store.search(
                MemoryQuery(text="banana apple", top_k=5)
            )
            assert [h.id for h in hits] == ["rel"]
        finally:
            store.close()

    async def test_cutoff_is_configurable(self, tmp_path):
        store = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=_FakeEmbedder(),
            min_similarity=0.0,
        )
        await store.write(MemoryItem(id="noise", content="apple banana"))
        # With the cutoff disabled, even a zero-similarity hit is returned
        hits = await store.search(MemoryQuery(text="xyzzy", top_k=5))
        assert [h.id for h in hits] == ["noise"]
