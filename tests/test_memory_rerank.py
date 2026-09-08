"""
Memory cross-tier rerank (§3.1 of the 2026-08-15 opportunities plan) —
Test Suite.

Covers:
  - _rerank_tier_results (pure): normalized-score ranking, tier
    tie-breaker (AC-4.17 preserved for equal scores), dedup, top_k cut
  - Unscored tiers (keyword/recency hits, score=-1) rank as tier-best
  - A strong LTM hit is no longer masked by weak MTM/STM hits
  - Stores attach scores: MTM/LTM semantic paths set item.score
  - recall() end-to-end through a real MemoryManager with fake tier
    stores returning scored items
  - MemoryItem.score is transient: not persisted in to_dict()

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_memory_rerank.py -v
"""

from __future__ import annotations

import pytest

from model_harness.memory.dtos import MemoryItem
from model_harness.memory.manager import _rerank_tier_results
from model_harness.memory.mtm import MTMStore
from model_harness.memory.stm import STMStore


def _item(item_id: str, content: str = "", score: float = -1.0) -> MemoryItem:
    return MemoryItem(id=item_id, content=content or item_id, score=score)


# ================================================================
# Pure rerank function
# ================================================================


class TestRerankPure:
    def test_strong_ltm_outranks_weak_mtm(self):
        """The masking bug this change fixes: tier order used to bury the
        relevant LTM hit under weak MTM matches at the top_k cut."""
        hits = {
            "mtm": [_item("m1", score=0.31), _item("m2", score=0.30)],
            "ltm": [_item("l1", score=0.95)],
        }
        ranked = _rerank_tier_results(hits, top_k=2)
        assert [i.id for i in ranked] == ["l1", "m1"]

    def test_tier_preference_breaks_score_ties(self):
        """AC-4.17 preserved: equal scores prefer STM > MTM > LTM."""
        hits = {
            "ltm": [_item("l1", score=0.8)],
            "mtm": [_item("m1", score=0.8)],
            "stm": [_item("s1", score=0.8)],
        }
        ranked = _rerank_tier_results(hits, top_k=3)
        assert [i.id for i in ranked] == ["s1", "m1", "l1"]

    def test_unscored_keyword_hit_mid_band(self):
        """Unscored keyword hits (score=-1 → DEFAULT_KEYWORD_SCORE=0.55)
        rank above weak semantic hits but below strong ones."""
        from model_harness.memory.manager import DEFAULT_KEYWORD_SCORE

        assert DEFAULT_KEYWORD_SCORE == 0.55
        hits = {
            "stm": [_item("s1")],                 # 0.55
            "mtm": [_item("m1", score=0.31)],     # below keyword band
            "ltm": [_item("l1", score=0.95)],     # above keyword band
        }
        ranked = _rerank_tier_results(hits, top_k=3)
        assert [i.id for i in ranked] == ["l1", "s1", "m1"]

    def test_unscored_tier_preserves_within_order(self):
        hits = {
            "stm": [_item("s1"), _item("s2")],
        }
        ranked = _rerank_tier_results(hits, top_k=5)
        # Both take the keyword default; original within-tier order kept.
        assert [i.id for i in ranked] == ["s1", "s2"]

    def test_dedup_prefers_earlier_tier(self):
        shared = _item("dup", score=0.8)
        hits = {
            "stm": [shared],
            "mtm": [_item("dup", score=0.99)],  # same id, different score
        }
        ranked = _rerank_tier_results(hits, top_k=5)
        assert [i.id for i in ranked] == ["dup"]
        assert ranked[0].score == 0.8  # the STM occurrence won

    def test_top_k_cut(self):
        hits = {
            "mtm": [_item(f"m{i}", score=0.9 - i * 0.1) for i in range(5)],
        }
        ranked = _rerank_tier_results(hits, top_k=3)
        assert [i.id for i in ranked] == ["m0", "m1", "m2"]

    def test_empty_and_missing_tiers(self):
        assert _rerank_tier_results({}, top_k=5) == []
        assert _rerank_tier_results({"mtm": []}, top_k=5) == []

    def test_raw_scores_compare_across_tiers(self):
        hits = {
            "mtm": [_item("m1", score=0.99)],
            "ltm": [_item("l1", score=0.40)],
        }
        ranked = _rerank_tier_results(hits, top_k=2)
        # Strong MTM beats weak LTM despite tier order — raw comparison.
        assert [i.id for i in ranked] == ["m1", "l1"]


# ================================================================
# Stores attach scores
# ================================================================


class TestStoresAttachScores:
    def test_mtm_semantic_search_sets_score(self, tmp_path):
        """MTM's semantic path must attach cosine similarity so recall
        can rerank. Uses a deterministic fake embedder."""

        class FakeEmbedder:
            dim = 4
            degraded = False

            async def embed(self, text: str) -> list[float]:
                table = {
                    "alpha": [1.0, 0.0, 0.0, 0.0],
                    "alpha beta": [0.7071, 0.7071, 0.0, 0.0],
                    "zzz": [0.0, 0.0, 0.0, 1.0],
                    "query alpha": [1.0, 0.1, 0.0, 0.0],
                }
                return table.get(text, [0.0, 0.0, 1.0, 0.0])

        mtm = MTMStore(
            db_path=str(tmp_path / "mtm.db"),
            embedding_provider=FakeEmbedder(),
            embedding_dim=4,
        )
        import asyncio

        async def run():
            await mtm.write(MemoryItem(id="a", content="alpha"))
            await mtm.write(MemoryItem(id="b", content="zzz"))
            from model_harness.memory.dtos import MemoryQuery

            hits = await mtm.search(
                MemoryQuery(text="query alpha", top_k=5)
            )
            return hits

        hits = asyncio.run(run())
        assert hits, "expected at least one semantic hit"
        scored = [h for h in hits if h.id == "a"]
        assert scored, "the related item must be found"
        assert 0.0 < scored[0].score <= 1.0

    def test_score_not_persisted_in_to_dict(self):
        item = _item("x", score=0.9)
        d = item.to_dict()
        assert "score" not in d


# ================================================================
# recall() end-to-end with fake tier stores
# ================================================================


class FakeTierStore:
    """Returns scripted hits (already scored) for any query."""

    def __init__(self, hits):
        self._hits = hits

    async def search(self, query):
        return list(self._hits)


class TestRecallEndToEnd:
    @pytest.mark.asyncio
    async def test_recall_surfaces_relevant_ltm(self):
        """The original masking scenario end-to-end: the 0.95 LTM hit
        surfaces first; the unscored STM keyword hit sits mid-band above
        the weak MTM hit."""
        from model_harness.memory.manager import MemoryManager

        manager = MemoryManager(
            stm=FakeTierStore([_item("s1")]),
            mtm=FakeTierStore([_item("m1", score=0.31)]),
            ltm=FakeTierStore([_item("l1", score=0.95)]),
        )
        results = await manager.recall("anything", top_k=3)
        assert [r.id for r in results] == ["l1", "s1", "m1"]

    @pytest.mark.asyncio
    async def test_recall_tier_tiebreak(self):
        """Equal scores across tiers → tier order wins (the AC-4.17
        guarantee for equal-confidence hits)."""
        from model_harness.memory.manager import MemoryManager

        manager = MemoryManager(
            stm=FakeTierStore([_item("s1", score=0.8)]),
            mtm=FakeTierStore([_item("m1", score=0.8)]),
            ltm=FakeTierStore([_item("l1", score=0.8)]),
        )
        results = await manager.recall("anything", top_k=3)
        assert [r.id for r in results] == ["s1", "m1", "l1"]
