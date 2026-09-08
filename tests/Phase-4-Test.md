# Phase 4 — Memory Systems: Test Suite & Validation Guide

> **Status**: Complete
> **Test File**: `tests/test_phase4.py`
> **Modules Under Test**: `model_harness/memory/`

---

## 1. Test Suite Overview

| Category | Tests | Acceptance Criteria |
|----------|-------|---------------------|
| STM (Ring Buffer) | 5 | AC-4.1 through AC-4.5 |
| MTM (SQLite + Embeddings) | 5 | AC-4.6 through AC-4.10 |
| LTM (Vector DB + Summarization) | 5 | AC-4.11 through AC-4.15 |
| MemoryManager (Orchestrator) | 3 | AC-4.16, AC-4.17, AC-4.19 |
| Edge Cases & Integration | 11 | AC-4.18 stub, AC-4.20, AC-4.21, AC-4.22/4.23 integration, utility tests |
| **Total** | **29** | |

---

## 2. Prerequisites

```bash
# Activate virtual environment
venv\Scripts\activate   # Windows
source venv/bin/activate  # Linux/macOS

# Install test dependencies (if not already)
pip install pytest pytest-asyncio pyflakes flake8
```

---

## 3. Running the Tests

### Full Suite

```bash
pytest tests/test_phase4.py -v
```

### By Test Class

```bash
# STM only
pytest tests/test_phase4.py::TestSTM -v

# MTM only
pytest tests/test_phase4.py::TestMTM -v

# LTM only
pytest tests/test_phase4.py::TestLTM -v

# MemoryManager only
pytest tests/test_phase4.py::TestMemoryManager -v

# Edge cases
pytest tests/test_phase4.py::TestEdgeCases -v
```

### Single Test

```bash
pytest tests/test_phase4.py::TestSTM::test_ac4_1_evict_by_item_count -v
```

### With Coverage (if pytest-cov installed)

```bash
pytest tests/test_phase4.py -v --cov=model_harness.memory --cov-report=term-missing
```

---

## 4. Syntax & Import Validation

```bash
# Flake8 (style + complexity)
flake8 model_harness/memory --max-line-length=120
flake8 tests/test_phase4.py --max-line-length=120

# Pyflakes (logic errors, unused imports)
pyflakes model_harness/memory
pyflakes tests/test_phase4.py

# Static type checking (if mypy installed)
mypy model_harness/memory --ignore-missing-imports
```

---

## 5. Test-to-AC Mapping

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac4_1_evict_by_item_count` | AC-4.1 | STM evicts oldest when item count exceeds max |
| `test_ac4_2_evict_by_token_budget` | AC-4.2 | STM evicts oldest when token budget exceeded |
| `test_ac4_3_context_window` | AC-4.3 | `get_context_window()` limits by token budget, chronological order |
| `test_ac4_4_search_recent` | AC-4.4 | Empty query returns recent items (reverse chronological) |
| `test_ac4_5_search_text_filter` | AC-4.5 | Text and importance filtering in STM search |
| `test_ac4_6_bulk_write_read` | AC-4.6 | 1000-item bulk write/read with correctness verification |
| `test_ac4_7_semantic_search` | AC-4.7 | LIKE-based text search returns relevant items |
| `test_ac4_8_time_range_filter` | AC-4.8 | `start_time`/`end_time` filters |
| `test_ac4_9_agent_isolation` | AC-4.9 | `agent_id` scoping |
| `test_ac4_10_update_persists` | AC-4.10 | `update()` persists in SQLite |
| `test_ac4_11_write_and_retrieve` | AC-4.11 | LTM write + text search |
| `test_ac4_12_summarization_stub` | AC-4.12 | Summarization path exists (no harness = passthrough) |
| `test_ac4_13_importance_decay_stub` | AC-4.13 | `consolidate()` stub doesn't crash |
| `test_ac4_14_agent_clear` | AC-4.14 | `clear(agent_id)` is scoped |
| `test_ac4_15_embedding_fallback` | AC-4.15 | `FallbackEmbeddingEngine` produces valid 384-dim vectors |
| `test_ac4_16_tier_routing` | AC-4.16 | High-importance items promote from STM → MTM |
| `test_ac4_17_cross_tier_recall` | AC-4.17 | `recall()` merges results across tiers, no duplicates |
| `test_ac4_19_write_latency` | AC-4.19 | STM write < 200ms |
| `test_empty_store_operations` | — | Read/search/delete on empty stores return safe defaults |
| `test_concurrent_writes` | — | Concurrent writes don't corrupt STM ring buffer |
| `test_clear_session` | — | `clear_session()` removes items from all tiers |
| `test_summarize_context` | — | `summarize_context()` produces structured output |
| `test_token_savings_simulation` | AC-4.20 | Context window limits token usage vs full history |
| `test_cross_session_recall` | AC-4.21 | Prior-session memories retrievable in new session |
| `test_memory_manager_forget` | — | `forget()` removes from all tiers |
| `test_memory_query_filters` | — | Multi-filter query (text + importance + agent + session) |
| `test_estimate_tokens_utility` | — | `estimate_tokens()` helper function |
| `test_memory_tier_enum` | — | `MemoryTier` enum values |
| `test_memory_item_to_dict` | — | `MemoryItem.to_dict()` / `from_dict()` round-trip |

---

## 6. Known Limitations

| Item | Status | Notes |
|------|--------|-------|
| AC-4.18 (Cascade Promotion) | Not tested | Requires multi-step scenario with access counting; deferred to integration phase |
| AC-4.22 (Agent Integration) | Not tested | Requires Phase 3 Agent Framework dependency |
| AC-4.23 (Workflow Integration) | Not tested | Requires Phase 5 Workflow Engine dependency |
| Flake8 C901 (Too complex) | 4 warnings | `.search()` methods exceed complexity threshold of 10 — acceptable per PRD, refactor candidate |
| EmbeddingProvider not tested | — | Requires `sentence-transformers` or API key; tested via `FallbackEmbeddingEngine` instead |

---

## 7. Fixture Architecture

| Fixture | Scope | Notes |
|---------|-------|-------|
| `stm` | Function | Fresh `STMStore(max_items=100, max_tokens=10000)` per test |
| `mtm` | Function | Temp SQLite file, auto-deleted after test |
| `ltm` | Function | Temp directory, auto-deleted after test |
| `manager` | Function | Composes `stm` + `mtm` + `ltm` |
| `basic_item` | Function | Pre-built `MemoryItem` with sample content |
| `_make_items(n, ...)` | Helper | Creates `n` `MemoryItem` objects with configurable attributes |

---

*End of Phase 4 Test Guide. See `Phase-4-Test-Result.md` for the latest run results.*
