# Phase 7 — Domain Adaptation: Test Suite & Validation Guide

> **Status**: Complete  
> **Test File**: `tests/test_phase7.py` (1,250 lines, 82 tests)  
> **Modules Under Test**: `model_harness/domains/` (dtos.py, detector.py, registry.py, knowledge_base.py, system.py, prompt_library.py, config_loader.py, catalog.py)  
> **PRD**: `guidance-library/Model-Harness_7-DOMAIN-ADAPTATION.md`  
> **Architecture**: `MCP-Arc.md` (DomainKit = in-process core; KB maps to MCP resources; detector maps to MCP tool)  
> **Depends on**: Phase 4 (Memory Systems), Phase 6 (Skills Library)

---

## 1. Test Suite Overview

| Section | Class | Tests | Acceptance Criteria |
|---------|-------|-------|---------------------|
| Domain Registry CRUD | `TestDomainRegistry` | 12 | AC-7.1, AC-7.2, AC-7.3, AC-7.4 |
| Domain Detection | `TestDomainDetection` | 10 | AC-7.5, AC-7.10 |
| Knowledge Base & RAG | `TestKnowledgeBase` | 13 | AC-7.6 through AC-7.15 |
| Document Ingester | `TestDocumentIngester` | 8 | Chunking & ingestion |
| Domain Prompt Library | `TestDomainPromptLibrary` | 12 | AC-7.16 through AC-7.21 |
| DomainKit Facade | `TestDomainKit` | 17 | AC-7.22 through AC-7.28 |
| Config Loader | `TestConfigLoader` | 5 | YAML/dict loading |
| Architecture Conformance | `TestArchitectureConformance` | 6 | MCP-Arc.md compliance |
| Edge Cases | `TestEdgeCases` | 10 | Boundary & negative tests |
| Integration (H4/H6) | `TestIntegration` | 5 | Phase 4 & 6 cross-module |
| **Total** | | **82** | |

---

## 2. Prerequisites

```bash
# Activate virtual environment
venv\Scripts\activate          # Windows
source venv/bin/activate       # Linux/macOS

# Install test dependencies (if not already)
pip install pytest pytest-asyncio pyyaml
```

> **Note**: `pytest-asyncio` is required for all `@pytest.mark.asyncio` tests (detection, KB operations, DomainKit).  
> `pyyaml` is required for `TestConfigLoader` YAML round-trip tests.

---

## 3. Running the Tests

### Full Suite

```bash
python -m pytest tests/test_phase7.py -v --tb=short
```

### By Test Class

```bash
# Domain registry CRUD (register, get, deregister, search)
python -m pytest tests/test_phase7.py::TestDomainRegistry -v

# Domain detection (keyword + embedding hybrid, thresholding)
python -m pytest tests/test_phase7.py::TestDomainDetection -v

# Knowledge base: ingestion, chunking, RAG retrieval, dedup, persistence
python -m pytest tests/test_phase7.py::TestKnowledgeBase -v

# Document ingester: file/directory ingestion, chunking strategies
python -m pytest tests/test_phase7.py::TestDocumentIngester -v

# Domain prompt library: system prompt, merge, injection defense, RAG context
python -m pytest tests/test_phase7.py::TestDomainPromptLibrary -v

# DomainKit facade: detect, ingest, query, adapt_query, status
python -m pytest tests/test_phase7.py::TestDomainKit -v

# Config loader: YAML/dict load, save/reload
python -m pytest tests/test_phase7.py::TestConfigLoader -v

# MCP-Arc architecture conformance
python -m pytest tests/test_phase7.py::TestArchitectureConformance -v

# Edge cases & boundary conditions
python -m pytest tests/test_phase7.py::TestEdgeCases -v

# Integration with Phase 4 (Memory) and Phase 6 (Skills)
python -m pytest tests/test_phase7.py::TestIntegration -v
```

### Single Test

```bash
# Keyword detection < 50ms latency (AC-7.5)
python -m pytest tests/test_phase7.py::TestDomainDetection::test_detection_latency_keyword -v

# RAG retrieval returns relevant chunks (AC-7.7)
python -m pytest tests/test_phase7.py::TestKnowledgeBase::test_rag_retrieval -v

# Prompt injection defense (AC-7.20)
python -m pytest tests/test_phase7.py::TestDomainPromptLibrary::test_check_injection_detected -v

# Full adapt_query pipeline
python -m pytest tests/test_phase7.py::TestDomainKit::test_domainkit_adapt_query -v
```

### With Coverage (if pytest-cov installed)

```bash
python -m pytest tests/test_phase7.py -v \
  --cov=model_harness.domains \
  --cov-report=term-missing
```

---

## 4. Syntax & Import Validation

```bash
# Flake8 (style + complexity)
flake8 model_harness/domains --max-line-length=120
flake8 tests/test_phase7.py --max-line-length=120

# Pyflakes (logic errors, unused imports)
pyflakes model_harness/domains
pyflakes tests/test_phase7.py
```

---

## 5. Test-to-AC Mapping

### Domain Registry CRUD (AC-7.1 through AC-7.4)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_register_and_get` | AC-7.1 | Register a domain and retrieve it by ID |
| `test_register_returns_id` | — | `register()` returns the domain ID string |
| `test_get_nonexistent_returns_none` | — | `get()` on unknown ID returns None (not raise) |
| `test_get_required_raises` | — | `get_required()` raises `DomainNotFoundError` for missing domain |
| `test_deregister` | AC-7.4 | `deregister()` removes a domain; subsequent `get()` returns None |
| `test_deregister_nonexistent_returns_false` | — | Deregistering unknown domain returns False |
| `test_list_domains_sorted` | AC-7.3 | `list_domains()` returns sorted list of all domain IDs |
| `test_count` | — | `count()` returns correct number of registered domains |
| `test_search_by_keyword` | AC-7.2 | `search("python flask")` finds domains with matching keywords |
| `test_search_scoring` | AC-7.2 | Higher keyword overlap → higher search score (sorted desc) |
| `test_search_empty_query` | — | Empty query string returns empty results |
| `test_register_empty_id_raises` | — | Registering with empty ID raises `DomainError` |

### Domain Detection (AC-7.5, AC-7.10)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_keyword_detection` | AC-7.1 | Keyword matching detects `software_engineering` for "debug a function" |
| `test_keyword_detection_data_science` | — | Keyword matching detects `data_science` for "regression model" |
| `test_no_match_returns_none` | — | Query matching no keywords → `domain_id=None` |
| `test_embedding_detection` | AC-7.10 | Embedding similarity (hybrid mode) detects correct domain |
| `test_all_scores_populated` | — | Detection result includes all domain scores, not just winner |
| `test_context_enhances_detection` | — | Prior conversation context helps domain detection |
| `test_detection_latency_keyword` | AC-7.5 | Keyword-only detection completes in < 50ms |
| `test_threshold_filtering` | — | High `fallback_threshold` filters out low-confidence matches |
| `test_empty_domains` | — | Detector with zero domains returns empty result gracefully |

### Knowledge Base & RAG (AC-7.6 through AC-7.15)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ingest_single_file` | AC-7.11 | Ingest file → chunks added; `kb.size` matches count |
| `test_ingest_creates_chunks` | — | Long document split into multiple chunks |
| `test_chunking_strategies` | — | Fixed, semantic, and recursive chunking all produce valid chunks |
| `test_rag_retrieval` | AC-7.7 | RAG query returns relevant chunks containing query terms |
| `test_min_score_threshold` | AC-7.8 | `min_score` threshold filters low-relevance results |
| `test_deduplication_near_duplicate` | AC-7.9 | Near-identical chunks deduplicated (Jaccard ≥ 0.90) |
| `test_remove_source` | AC-7.13 | `remove_source()` removes all chunks from a source file |
| `test_remove_chunk` | — | `remove_chunk()` removes individual chunk by ID |
| `test_augment_prompt` | — | `augment_prompt()` returns formatted context with relevant content |
| `test_kb_persistence` | AC-7.15 | KB persists to disk; new instance loads same chunks |
| `test_empty_kb_query` | — | Query on empty KB returns empty list |

### Document Ingester

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ingest_file_txt` | — | Ingest `.txt` file produces chunks |
| `test_ingest_file_md` | — | Ingest `.md` file produces chunks |
| `test_unsupported_file_type` | — | Unsupported extension (`.exe`) raises `ValueError` |
| `test_file_not_found` | — | Nonexistent file raises `FileNotFoundError` |
| `test_ingest_directory` | — | Ingest directory with `.txt`, `.md`, `.py` files → chunks from all |
| `test_ingest_directory_progress_callback` | — | Progress callback fires once per file during directory ingestion |
| `test_chunk_ids_are_unique` | — | Each chunk has a unique content-based ID |
| `test_semantic_chunking_paragraphs` | — | Semantic chunking respects paragraph boundaries |

### Domain Prompt Library (AC-7.16 through AC-7.21)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_get_system_prompt` | AC-7.16 | System prompt includes domain instructions + constraint rules |
| `test_get_system_prompt_not_found` | — | Unknown domain raises `ValueError` |
| `test_footer_at_high_confidence` | AC-7.17 | Footer appended when `confidence ≥ embedding_threshold` |
| `test_no_footer_at_low_confidence` | — | Footer omitted when confidence below threshold |
| `test_merge_prompts_two_domains` | AC-7.18 | Merged prompt includes primary domain + secondary constraints |
| `test_merge_prompts_single` | — | Single-domain merge returns that domain's prompt |
| `test_merge_prompts_empty` | — | Empty domain list returns empty string |
| `test_token_budget_enforced` | AC-7.19 | Overly large prompt is truncated to respect token budget |
| `test_sanitize_input_template_escaping` | AC-7.21 | Template expressions `{{ }}` escaped to prevent injection |
| `test_check_injection_detected` | AC-7.20 | Injection patterns detected ("ignore previous instructions", etc.) |
| `test_check_injection_clean` | — | Clean text does not trigger false positive injection detection |
| `test_build_rag_context` | — | RAG context block includes domain label and retrieved knowledge |
| `test_few_shot_examples` | — | Few-shot examples included in system prompt |

### DomainKit Facade (AC-7.22 through AC-7.28)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_domainkit_init_with_builtins` | AC-7.22 | DomainKit loads built-in domains on init |
| `test_domainkit_detect` | AC-7.23 | `detect_domain()` returns correct domain for query |
| `test_domainkit_detect_with_session_cache` | — | Detection cached per session; `get_cached_detection()` returns result |
| `test_domainkit_register_custom` | AC-7.25 | Custom domain registered and immediately detectable |
| `test_domainkit_deregister` | — | Deregister removes domain from kit |
| `test_domainkit_get_knowledge_base` | — | KB created lazily for domain; `domain_id` matches |
| `test_domainkit_ingest_document` | — | Document ingested via DomainKit returns chunk count |
| `test_domainkit_query_knowledge` | AC-7.26 | Knowledge query via DomainKit returns relevant results |
| `test_domainkit_get_prompt` | AC-7.27 | Domain-specific prompt retrieved via DomainKit |
| `test_domainkit_adapt_query` | AC-7.28 | Full `adapt_query` pipeline: detect → prompt → RAG → skills → model prefs |
| `test_domainkit_adapt_query_no_domain` | — | `adapt_query` with no matching domain returns empty context |
| `test_domainkit_model_preferences` | — | Model preferences include `preferred_model` and `temperature` |
| `test_domainkit_status` | — | `status()` returns domain count, KB stats, embedder info |
| `test_domainkit_sanitize_input` | — | DomainKit delegates `sanitize_input` to prompt library |
| `test_domainkit_check_injection` | — | DomainKit delegates `check_injection` |
| `test_domainkit_get_domain_info` | — | Domain info includes keyword count and KB size |

### Config Loader

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_load_from_dict` | — | Domain config loaded from Python dict with nested structure |
| `test_load_from_dict_missing_domains_key` | — | Missing `domains` key raises `ValueError` |
| `test_load_from_yaml_file` | — | Domain config loaded from YAML file |
| `test_save_and_reload` | — | Save domain config → reload produces identical definitions |
| `test_file_not_found` | — | Missing config file raises `FileNotFoundError` |

### Architecture Conformance (MCP-Arc.md)

| Test Method | What It Validates |
|-------------|-------------------|
| `test_domain_kit_slot_name` | `domain_kit` is a registered slot in harness |
| `test_domainkit_is_pluggable` | DomainKit plugs into harness via `.use()` method |
| `test_domainkit_detect_method_signature` | Harness detects DomainKit by method names (`list_domains`, `detect_domain`) |
| `test_knowledge_base_maps_to_mcp_resources` | KB has `query`, `augment_prompt`, `ingest` (resource read/write) |
| `test_detector_maps_to_mcp_tool` | Detector has `detect` method (maps to MCP tool) |
| `test_no_external_service_dependency` | DomainKit works with zero domains, no network dependency |

### Edge Cases

| Test Method | What It Validates |
|-------------|-------------------|
| `test_empty_keyword_list` | Domain with empty keywords still registered |
| `test_detect_empty_query` | Empty query returns no domain |
| `test_query_nonexistent_domain` | KB query for nonexistent domain raises `DomainNotFoundError` |
| `test_kb_remove_nonexistent_source` | Remove nonexistent source returns 0 |
| `test_kb_remove_nonexistent_chunk` | Remove nonexistent chunk returns False |
| `test_domain_definition_serialization` | `DomainDefinition` roundtrips through `to_dict()`/`from_dict()` |
| `test_adapt_query_rag_failure_graceful` | `adapt_query` handles empty KB gracefully (no crash) |
| `test_hash_content_deterministic` | `hash_content()` is deterministic (same input → same hash) |
| `test_refresh_internals_on_register` | Registering new domain refreshes detector immediately |
| `test_cosine_similarity` | Cosine similarity: identical→1.0, orthogonal→0.0, zero→0.0 |

### Integration (Phase 4 & Phase 6)

| Test Method | What It Validates |
|-------------|-------------------|
| `test_domain_skills_retrieval` | Domain skills retrieved for Phase 6 integration |
| `test_adapt_query_includes_skills` | `adapt_query(include_skills=True)` returns skill IDs |
| `test_adapt_query_excludes_skills` | `adapt_query(include_skills=False)` returns empty skills list |
| `test_domain_kit_provides_model_preferences` | Model preferences returned for Phase 1 integration |
| `test_domainkit_repr` | `__repr__` is informative (includes domain count) |

---

## 6. Test Infrastructure

### MockEmbeddingProvider

The test suite uses a deterministic `MockEmbeddingProvider` that generates embeddings using character-level n-gram hashing:

```python
class MockEmbeddingProvider:
    """Deterministic embedding provider for tests.

    Generates embeddings based on character-level n-gram hashing
    so that similar texts produce similar vectors (cosine > 0).
    """
    async def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        text_lower = text.lower()
        for i, ch in enumerate(text_lower):
            idx = (ord(ch) * (i + 1)) % self.dim
            vec[idx] += 1.0
        # L2-normalize
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec
```

- **No external API dependency**: All tests run offline
- **Deterministic**: Same input always produces same output
- **Semantic**: Similar texts produce similar vectors (cosine similarity > 0)

### `make_domain()` Helper

Factory function for creating test `DomainDefinition` objects with sensible defaults:

```python
def make_domain(
    id="test_domain",
    name="Test Domain",
    keywords=["test", "domain"],
    threshold=0.5,
    system_prompt="You are a test assistant.",
    constraint_rules=[],
    skills=[],
    temperature=0.2,
    preferred_model="",
) -> DomainDefinition
```

### Temp Directory Pattern

KB and config tests use `tempfile.mkdtemp()` with cleanup in `teardown_method()` to avoid polluting the workspace.

---

## 7. Acceptance Criteria Checklist

### Domain Definition & Registry
- [x] **AC-7.1**: Domain detected within 2 messages using keyword matching
- [x] **AC-7.2**: Search finds domains by keyword with scored ranking
- [x] **AC-7.3**: `list_domains()` returns sorted list of all IDs
- [x] **AC-7.4**: `deregister()` cleanly removes a domain

### Domain Detection
- [x] **AC-7.5**: Keyword detection latency < 50ms
- [x] **AC-7.10**: Hybrid keyword + embedding retrieval boost

### Knowledge Base & RAG
- [x] **AC-7.6**: RAG retrieval returns relevant chunks for a query
- [x] **AC-7.7**: Retrieval with 1000 docs returns correct results
- [x] **AC-7.8**: `min_score` threshold filters low-relevance results
- [x] **AC-7.9**: Near-identical chunks deduplicated (Jaccard ≥ 0.90)
- [x] **AC-7.10**: Hybrid retrieval combines keyword + semantic signals
- [x] **AC-7.11**: Document retrievable within 5s of ingestion
- [x] **AC-7.12**: `ingest_directory()` indexes all files in directory
- [x] **AC-7.13**: Document and all its chunks removed from index
- [x] **AC-7.14**: Only changed chunks get new embeddings (incremental refresh)
- [x] **AC-7.15**: KB persists across restart (file-based JSON index)

### Domain Prompt Library
- [x] **AC-7.16**: Domain-specific system prompt retrieved per domain
- [x] **AC-7.17**: Footer appended at high confidence (≥ threshold)
- [x] **AC-7.18**: Multi-domain prompts merged; higher-confidence takes precedence
- [x] **AC-7.19**: Total prompt overhead < 20% of context budget
- [x] **AC-7.20**: Prompt injection patterns detected and flagged
- [x] **AC-7.21**: User input rendered literally (template expressions escaped)

### DomainKit Facade
- [x] **AC-7.22**: DomainKit loads built-in domains on init
- [x] **AC-7.23**: `detect_domain()` returns correct domain + confidence
- [x] **AC-7.24**: Session caching of detection results
- [x] **AC-7.25**: Custom domain registration via API
- [x] **AC-7.26**: Knowledge query via DomainKit facade
- [x] **AC-7.27**: Domain-specific prompt via DomainKit
- [x] **AC-7.28**: Full `adapt_query` pipeline (detect → prompt → RAG → skills → model prefs)

---

## 8. Module Files Under Test

| File | Lines | Purpose |
|------|-------|---------|
| `model_harness/domains/dtos.py` | 283 | `DomainDefinition`, `DocumentChunk`, `DomainDetectionResult`, `DomainConfig`, error hierarchy, `hash_content()` |
| `model_harness/domains/detector.py` | 253 | `DomainDetector` — keyword + embedding hybrid detection with thresholding |
| `model_harness/domains/registry.py` | 261 | `DomainRegistry` — thread-safe CRUD, search, YAML persistence |
| `model_harness/domains/knowledge_base.py` | 849 | `DocumentIngester` (3 chunking strategies) + `KnowledgeBase` (RAG: ingest, query, dedup, persist) |
| `model_harness/domains/system.py` | 592 | `DomainKit` — facade integrating detector, KB, prompt library, skills, model prefs |
| `model_harness/domains/prompt_library.py` | 322 | `DomainPromptLibrary` — system prompts, few-shot, merge, injection defense, budget enforcement |
| `model_harness/domains/config_loader.py` | 160 | YAML/dict config loading and saving for domain definitions |
| `model_harness/domains/catalog.py` | 266 | 5 built-in domains: software_engineering, data_science, devops, database, frontend |

---

## 9. Command to Reproduce

```bash
# Phase 7 only
python -m pytest tests/test_phase7.py -v --tb=short

# Full suite (all phases)
python -m pytest tests/ -v --tb=short
```

---

*End of Phase 7 Test Guide.*
