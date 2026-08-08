"""Semantic recall smoke test for the tiered memory subsystem (Memory tab).

NOT a pytest unit test — this exercises the real local sentence-transformers
embedding engine (downloads ~90 MB on first run) and is meant to be run
directly as a smoke test:

    venv/Scripts/python test_recall.py

It is safe by construction: everything runs in an isolated temp data dir;
the real ``data/`` memory stores are never touched.

For each query in the battery it prints the returned memories with their
cosine similarity scores and a PASS/FAIL verdict against the expectation,
then exits non-zero if any expectation failed.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

from model_harness.memory import (
    EmbeddingProvider,
    LTMStore,
    MTMStore,
    MemoryManager,
    STMStore,
)
from model_harness.memory.dtos import cosine_similarity

# ------------------------------------------------------------------ #
# Seed data: varied topics (preferences, facts, credentials, project)
# ------------------------------------------------------------------ #

SEED_MEMORIES = [
    "My favorite editor is Neovim with the gruvbox theme.",
    "Anna prefers dark mode and keyboard shortcuts over mouse navigation.",
    "The production database password is stored in the company vault, not in git.",
    "Kucatoo's deploy pipeline runs every Friday at 5pm UTC.",
    "The retro meetup is on the first Tuesday of each month.",
    "Bananas and potatoes are good sources of potassium.",
    "The wifi password for the guest network is written on the fridge.",
    "Tom's bicycle has a flat tire; he commutes by bus this week.",
]

# Each case: (query, top_k, expected_substrings or None for "expect empty",
#             description). A hit PASSES when every expected substring appears
# in the recalled contents; an "empty" case PASSES on zero results.
CASES = [
    # Direct matches — query clearly about one stored memory
    ("When does the deploy pipeline run?", 5, ["deploy pipeline"], "direct"),
    ("guest wifi password", 5, ["wifi password"], "direct"),
    # Paraphrase / synonym matches — wording differs from the stored text
    ("which text editor does the user like?", 5, ["Neovim"], "paraphrase"),
    ("foods rich in potassium", 5, ["potassium"], "paraphrase"),
    ("where are the database credentials kept?", 5, ["vault"], "paraphrase"),
    # Near-miss — related vocabulary, one specific memory expected
    ("flat tyre repair", 5, ["flat tire"], "near-miss"),
    # Negative queries — unrelated topic must return nothing (cutoff)
    ("quantum chromodynamics lattice gauge theory", 5, None, "negative"),
    ("12th century byzantine architecture mosaics", 5, None, "negative"),
    # top_k sanity — exactly top_k results on a multi-hit query
    ("password", 1, ["password"], "top_k=1 exact count"),
    ("password", 5, ["wifi password", "database password"], "top_k multi-hit"),
]


async def main() -> int:
    tmp = tempfile.mkdtemp(prefix="recall_smoke_")

    # Build the stack the same way factory._wire_memory does.
    embedder = EmbeddingProvider(
        remote_model="text-embedding-3-small",
        remote_api_key=os.environ.get("OPENAI_API_KEY") or None,
        remote_base_url=None,
    )
    mtm = MTMStore(db_path=f"{tmp}/memory/mtm.db", embedding_provider=embedder)
    ltm = LTMStore(storage_path=f"{tmp}/memory/ltm", embedding_provider=embedder)
    manager = MemoryManager(stm=STMStore(), mtm=mtm, ltm=ltm)
    manager._embedder = embedder

    failures = 0
    try:
        for content in SEED_MEMORIES:
            await manager.remember(content, importance=0.7)

        stats = await manager.stats()
        print(f"Seeded {len(SEED_MEMORIES)} memories "
              f"(provider={stats['embedding_provider']}, "
              f"degraded={stats['embedding_degraded']}, "
              f"backend={stats['ltm_vector_backend']})")
        if stats["embedding_degraded"]:
            print("FAIL: embedding provider is degraded — this smoke test "
                  "requires the local sentence-transformers engine")
            return 1
        print("=" * 72)

        for query, top_k, expected, kind in CASES:
            hits = await manager.recall(query, top_k=top_k)
            q_emb = await embedder.embed(query)
            print(f"[{kind}] {query!r} (top_k={top_k})")
            if not hits:
                print("    (no memories returned)")
            for h in hits:
                h_emb = await embedder.embed(h.content)
                score = cosine_similarity(q_emb, h_emb)
                print(f"    {score:.3f}  {h.content}")

            if expected is None:
                ok = hits == []
                reason = "expected empty result"
            else:
                contents = " | ".join(h.content for h in hits)
                ok = all(sub in contents for sub in expected)
                reason = f"expected to contain: {expected}"
                if ok and kind.startswith("top_k=1"):
                    ok = len(hits) == 1
                    reason += " and exactly 1 hit"
            print(f"    -> {'PASS' if ok else 'FAIL'} ({reason})")
            print("-" * 72)
            if not ok:
                failures += 1
    finally:
        manager.ltm.close()

    total = len(CASES)
    print(f"{total - failures}/{total} recall expectations passed")
    if failures:
        print(f"SMOKE TEST FAILED: {failures} case(s)")
        return 1
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
