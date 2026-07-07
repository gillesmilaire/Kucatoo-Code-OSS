# Phase 8 — User Personalization: Test Suite & Validation Guide

> **Status**: Complete  
> **Test File**: `tests/test_phase8.py` (1,420 lines, 104 tests)  
> **Modules Under Test**: `model_harness/user_profiles/` (dtos.py, profile_store.py, interaction_history.py, preference_learner.py, system.py, `__init__.py`)  
> **PRD**: `guidance-library/Model-Harness_8-USER-PERSONALIZATION.md`  
> **Architecture**: `MCP-Arc.md` (UserProfiles = in-process core, not MCP satellite)  
> **Depends on**: Phase 4 (Memory Systems), Phase 6 (Skills Library), Phase 7 (Domain Adaptation)

---

## 1. Test Suite Overview

| Section | Class | Tests | Acceptance Criteria |
|---------|-------|-------|---------------------|
| Profile CRUD Lifecycle | `TestProfileCRUD` | 14 | AC-8.1 through AC-8.4 |
| Profile Search & Tags | `TestProfileSearch` | 6 | Tag management, search |
| Profile Metadata | `TestProfileMetadata` | 3 | Metadata get/set |
| Interaction Recording | `TestInteractionRecording` | 11 | AC-8.5 through AC-8.8 |
| Model Usage Statistics | `TestModelUsageStats` | 3 | Usage & domain stats |
| Preference Management | `TestPreferenceManagement` | 13 | AC-8.9 through AC-8.14 |
| Preference Learning | `TestPreferenceLearning` | 14 | AC-8.15 through AC-8.18 |
| System Prompt Personalization | `TestSystemPromptPersonalization` | 8 | AC-8.19 through AC-8.21 |
| Preference Snapshots | `TestPreferenceSnapshots` | 5 | AC-8.22 |
| Persistence | `TestPersistence` | 4 | AC-8.23 |
| Architecture Conformance | `TestArchitectureConformance` | 7 | MCP-Arc.md compliance |
| Edge Cases | `TestEdgeCases` | 10 | Boundary & negative tests |
| Bulk & Performance | `TestBulkAndPerformance` | 4 | Performance bounds |
| Harness Integration | `TestHarnessIntegration` | 3 | Plug/unplug via `.use()` |
| **Total** | | **104** | |

---

## 2. Prerequisites

```bash
# Activate virtual environment
venv\Scripts\activate          # Windows
source venv/bin/activate       # Linux/macOS

# Install test dependencies (if not already)
pip install pytest pytest-asyncio
```

> **Note**: `pytest-asyncio` is required for all `@pytest.mark.asyncio` tests (profile creation, interaction recording, preference learning, persistence).  
> No external API keys are needed — all tests run fully offline using in-memory storage and temp directories.

---

## 3. Running the Tests

### Full Suite

```bash
python -m pytest tests/test_phase8.py -v --tb=short
```

### By Test Class

```bash
# Profile CRUD: create, get, update, delete, existence checks
python -m pytest tests/test_phase8.py::TestProfileCRUD -v

# Profile search by tag / display name
python -m pytest tests/test_phase8.py::TestProfileSearch -v

# Profile metadata get/set
python -m pytest tests/test_phase8.py::TestProfileMetadata -v

# Interaction recording: record, paginate, search, feedback
python -m pytest tests/test_phase8.py::TestInteractionRecording -v

# Model usage statistics and domain distribution
python -m pytest tests/test_phase8.py::TestModelUsageStats -v

# Explicit preference set/get/remove, validation, merge priority
python -m pytest tests/test_phase8.py::TestPreferenceManagement -v

# Preference learning: model affinity, response style, domain, temperature
python -m pytest tests/test_phase8.py::TestPreferenceLearning -v

# System prompt context: personalization strings for AI providers
python -m pytest tests/test_phase8.py::TestSystemPromptPersonalization -v

# Point-in-time preference snapshots
python -m pytest tests/test_phase8.py::TestPreferenceSnapshots -v

# Disk persistence: profiles + history survive restart
python -m pytest tests/test_phase8.py::TestPersistence -v

# MCP-Arc.md architecture conformance
python -m pytest tests/test_phase8.py::TestArchitectureConformance -v

# Edge cases: empty values, special chars, ring buffer, serialization
python -m pytest tests/test_phase8.py::TestEdgeCases -v

# Performance: lookup < 10ms, context gen < 50ms
python -m pytest tests/test_phase8.py::TestBulkAndPerformance -v

# Harness integration: plug/unplug, capabilities, full flow
python -m pytest tests/test_phase8.py::TestHarnessIntegration -v
```

### Single Test

```bash
# Create a profile (AC-8.1)
python -m pytest tests/test_phase8.py::TestProfileCRUD::test_create_profile -v

# Record interaction with feedback (AC-8.6)
python -m pytest tests/test_phase8.py::TestInteractionRecording::test_record_interaction_with_feedback -v

# Learn model preference from usage (AC-8.15)
python -m pytest tests/test_phase8.py::TestPreferenceLearning::test_learn_model_preference -v

# Explicit overrides learned (AC-8.10)
python -m pytest tests/test_phase8.py::TestPreferenceManagement::test_explicit_overrides_learned -v

# System prompt context with preferences (AC-8.20)
python -m pytest tests/test_phase8.py::TestSystemPromptPersonalization::test_context_excludes_overridden_learned -v

# Persistence across restart (AC-8.23)
python -m pytest tests/test_phase8.py::TestPersistence::test_profile_persists_to_disk -v
```

### With Coverage (if pytest-cov installed)

```bash
python -m pytest tests/test_phase8.py -v \
  --cov=model_harness.user_profiles \
  --cov-report=term-missing
```

---

## 4. Syntax & Import Validation

```bash
# Flake8 (style + complexity)
flake8 model_harness/user_profiles --max-line-length=120
flake8 tests/test_phase8.py --max-line-length=120

# Pyflakes (logic errors, unused imports)
pyflakes model_harness/user_profiles
pyflakes tests/test_phase8.py
```

---

## 5. Test-to-AC Mapping

### Profile CRUD Lifecycle (AC-8.1 through AC-8.4)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_create_profile` | AC-8.1 | Create a new user profile; `exists()` returns True |
| `test_create_profile_with_preferences` | AC-8.1 | Create profile with initial preferences dict |
| `test_create_duplicate_updates` | AC-8.1 | Creating existing profile updates instead of error |
| `test_create_empty_user_id_raises` | — | Empty user_id raises `UserProfileError` |
| `test_get_profile` | AC-8.2 | Get profile returns dict with all fields |
| `test_get_profile_not_found` | — | Get nonexistent profile returns None |
| `test_get_profile_object` | — | `get_profile_object()` returns `UserProfile` instance |
| `test_get_profile_required_raises` | — | `get_profile_required()` raises `UserNotFoundError` |
| `test_delete_profile` | AC-8.4 | Delete profile; `exists()` returns False after |
| `test_delete_profile_not_found` | — | Delete nonexistent returns False |
| `test_delete_profile_clears_history` | — | Delete also clears interaction history |
| `test_update_profile` | AC-8.3 | Update profile fields via dict of changes |
| `test_update_profile_not_found` | — | Update nonexistent raises `UserNotFoundError` |
| `test_exists` | — | `exists()` returns correct boolean for present/absent |

### Profile Search & Tags

| Test Method | What It Validates |
|-------------|-------------------|
| `test_search_by_display_name` | Search profiles by display name substring (case-insensitive) |
| `test_search_by_tag` | Search profiles by exact tag (case-insensitive) |
| `test_add_tag` | Add a tag to a profile |
| `test_add_duplicate_tag` | Adding duplicate tag is idempotent (no duplicates) |
| `test_remove_tag` | Remove a tag; returns True if present |
| `test_remove_nonexistent_tag` | Remove nonexistent tag returns False |

### Profile Metadata

| Test Method | What It Validates |
|-------------|-------------------|
| `test_set_metadata` | Set a metadata key/value on a profile |
| `test_get_metadata_default` | Get missing metadata returns provided default |
| `test_set_metadata_overwrites` | Set same key twice overwrites previous value |

### Interaction Recording (AC-8.5 through AC-8.8)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_record_interaction` | AC-8.5 | Record an interaction; count increments |
| `test_record_interaction_increments_count` | — | 5 interactions → `interaction_count == 5` |
| `test_record_interaction_with_feedback` | AC-8.6 | Positive/negative feedback counted correctly |
| `test_record_interaction_invalid_feedback` | — | Invalid feedback string defaults to `NONE`, no raise |
| `test_record_interaction_auto_creates_history` | — | Recording interaction without profile still stores history |
| `test_get_interaction_history` | AC-8.7 | History returned newest-first |
| `test_get_interaction_history_pagination` | — | Pagination via offset works (no overlap between pages) |
| `test_clear_interaction_history` | — | Clear history returns count removed |
| `test_get_feedback_summary` | AC-8.8 | Feedback summary aggregates by type |
| `test_search_interactions_by_model` | — | Search filtered by `model_used` |
| `test_search_interactions_by_feedback` | — | Search filtered by feedback type |

### Model Usage Statistics

| Test Method | What It Validates |
|-------------|-------------------|
| `test_model_usage_stats` | Per-model counts, favorite model, total requests |
| `test_model_usage_stats_empty` | Empty stats for user with no interactions |
| `test_domain_distribution` | Interactions counted per domain |

### Preference Management (AC-8.9 through AC-8.14)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_set_preference` | AC-8.9 | Set an explicit preference |
| `test_set_multiple_preferences` | — | Multiple preferences coexist |
| `test_remove_preference` | AC-8.9 | Remove preference; `get_preference` returns None |
| `test_remove_nonexistent_preference` | — | Remove nonexistent returns False |
| `test_get_preference_default` | — | Get missing preference returns default |
| `test_explicit_overrides_learned` | AC-8.10 | Explicit preferences override learned ones in merge |
| `test_merged_preferences_fills_gaps` | AC-8.11 | Learned preferences fill gaps not covered by explicit |
| `test_preference_validation_temperature_numeric` | — | Valid numeric temperature accepted |
| `test_preference_validation_temperature_out_of_range` | — | Temperature > 2.0 raises `PreferenceValidationError` |
| `test_preference_validation_max_tokens` | — | Valid positive int accepted; negative raises |
| `test_preference_validation_max_tokens_non_int` | — | Non-int max_tokens raises |
| `test_preference_on_nonexistent_user_raises` | — | Set preference on ghost user raises `UserNotFoundError` |

### Preference Learning (AC-8.15 through AC-8.18)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_learn_model_preference` | AC-8.15 | Most-used model becomes preferred |
| `test_learn_response_style_concise` | — | Short avg response → "concise" style learned |
| `test_learn_response_style_verbose` | — | Long avg response → "verbose" style learned |
| `test_learn_does_not_override_explicit` | AC-8.16 | Learning never overwrites explicit preferences |
| `test_learn_with_no_history` | — | Learning with zero interactions returns empty list |
| `test_learn_with_insufficient_evidence` | AC-8.17 | Below `min_evidence` threshold → no proposals |
| `test_learn_stores_confidence_scores` | AC-8.18 | Learned preferences have confidence scores in [0, 1] |
| `test_learn_model_preference_feedback_weighted` | — | Positive feedback boosts model preference confidence |
| `test_learn_temperature_preference` | — | Kimi (high-temp) usage → "high" temperature learned |
| `test_learn_domain_preference` | — | Majority-domain interactions → domain learned |
| `test_learned_preference_becomes_active_after_explicit_removal` | — | Removing explicit reverts to learned value |
| `test_repeated_learning_updates_scores` | — | More evidence → confidence does not decrease |

### System Prompt Personalization (AC-8.19 through AC-8.21)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_get_system_prompt_context_empty` | AC-8.19 | Empty context for new user with no prefs/interactions |
| `test_get_system_prompt_context_not_found` | — | Nonexistent user returns empty string |
| `test_context_includes_display_name` | — | Context includes `User: <display_name>` |
| `test_context_includes_preferences` | — | Context lists explicit preferences |
| `test_context_includes_learned_preferences` | — | Context lists learned prefs with confidence % |
| `test_context_includes_interaction_count` | — | Context shows total interaction count |
| `test_context_excludes_overridden_learned` | AC-8.20 | Overridden learned prefs not duplicated in context |
| `test_context_no_preferences_only_interactions` | — | Context with only interactions shows count |

### Preference Snapshots (AC-8.22)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_create_snapshot` | AC-8.22 | Snapshot captures current merged preferences |
| `test_snapshot_explicit_confidence_is_1` | — | Explicit preferences scored 1.0 confidence |
| `test_snapshot_includes_learned_scores` | — | Learned preferences keep their confidence scores |
| `test_snapshot_interaction_count` | — | Snapshot includes interaction count at capture time |
| `test_snapshot_to_dict` | — | Snapshot serializes to JSON-compatible dict |

### Persistence (AC-8.23)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_profile_persists_to_disk` | AC-8.23 | Profile survives restart (new instance loads from disk) |
| `test_history_persists_to_disk` | AC-8.23 | Interaction history survives restart |
| `test_preferences_persist` | — | Explicit preferences survive restart |
| `test_learned_preferences_persist` | — | Learned preferences + scores survive restart |

### Architecture Conformance (MCP-Arc.md)

| Test Method | What It Validates |
|-------------|-------------------|
| `test_user_profiles_slot_name` | `user_profiles` is a registered slot in `ModelHarness.SLOT_NAMES` |
| `test_userprofiles_is_pluggable` | `UserProfiles` plugs into harness via `.use()` and returns True |
| `test_userprofiles_detect_method_signature` | Harness auto-detects `UserProfiles` by protocol method names |
| `test_implements_iuserprofiles_protocol` | `UserProfiles` implements all 4 `IUserProfiles` protocol methods |
| `test_no_external_service_dependency` | `UserProfiles` works with no network, no API keys |
| `test_in_process_core_not_mcp` | Phase 8 has NO MCP server methods (connect_mcp_server, list_resources) |
| `test_composes_three_subcomponents` | `UserProfiles` composes `ProfileStore` + `InteractionHistory` + `PreferenceLearner` |

### Edge Cases

| Test Method | What It Validates |
|-------------|-------------------|
| `test_empty_query_response` | Recording with all-empty fields works |
| `test_special_chars_in_user_id` | User IDs with `@`, `.`, etc. are handled |
| `test_long_display_name` | 1000-char display name stored correctly |
| `test_many_interactions_ring_buffer` | Ring buffer evicts oldest at `max_per_user` |
| `test_concurrent_users` | Multiple users' data isolated, no cross-contamination |
| `test_profile_serialization_roundtrip` | `UserProfile.to_dict()` / `from_dict()` roundtrips |
| `test_interaction_serialization_roundtrip` | `InteractionRecord.to_dict()` / `from_dict()` roundtrips |
| `test_search_empty_profiles` | Search on empty store returns empty list |
| `test_status_returns_info` | `status()` returns profile count, interactions, config |
| `test_repr` | `__repr__` is informative (includes profile/interaction counts) |
| `test_export_all_profiles` | Export all profiles as list of dicts |
| `test_list_user_ids` | `list_user_ids()` returns all IDs |

### Bulk & Performance

| Test Method | What It Validates |
|-------------|-------------------|
| `test_bulk_profile_creation` | 50 profiles created without issue |
| `test_bulk_interactions` | 100 interactions recorded without issue |
| `test_preference_lookup_latency` | Preference lookup < 10ms per call (100 calls measured) |
| `test_context_generation_latency` | System prompt context gen < 50ms |

### Harness Integration

| Test Method | What It Validates |
|-------------|-------------------|
| `test_plug_and_unplug` | `UserProfiles` plugs via `.use()`, unplugs via `.remove()` |
| `test_harness_capabilities_reflect_profiles` | `harness.capabilities["user_profiles"]` shows module name |
| `test_record_interaction_via_harness` | Full flow: create profile + record interaction via harness |

---

## 6. Test Infrastructure

### `make_profiles()` Helper

Factory function for creating a `UserProfiles` instance with temp storage directories:

```python
def make_profiles(
    profile_path: Optional[str] = None,
    history_path: Optional[str] = None,
    min_evidence: int = 3,
    min_confidence: float = 0.3,
) -> UserProfiles:
    """Create a UserProfiles instance with temp storage."""
    return UserProfiles(
        profile_storage_path=profile_path or tempfile.mkdtemp(),
        history_max_per_user=500,
        history_storage_path=history_path,
        min_evidence=min_evidence,
        min_confidence=min_confidence,
        load_on_init=True,
    )
```

### `seed_interactions()` Helper

Async helper to seed N interactions for a user with configurable model, feedback, response length, and domain:

```python
async def seed_interactions(
    profiles: UserProfiles,
    user_id: str,
    count: int,
    *,
    model: str = "deepseek-v4-pro",
    feedback: str = "none",
    response_len: int = 100,
    domain: str = "",
) -> None
```

### Temp Directory Pattern

All tests use `tempfile.mkdtemp()` for isolated storage. Persistence tests create their own temp directory in `setup_method()` and clean up in `teardown_method()` via `shutil.rmtree()`.

---

## 7. Acceptance Criteria Checklist

### Profile Management

- [x] **AC-8.1**: Create a new user profile with unique user_id
- [x] **AC-8.2**: Retrieve profile by user_id
- [x] **AC-8.3**: Update profile fields (display_name, preferences, metadata)
- [x] **AC-8.4**: Delete a profile and clear associated data

### Interaction Tracking

- [x] **AC-8.5**: Record user interaction (query, response, feedback)
- [x] **AC-8.6**: Feedback type recorded and aggregated (positive/negative counts)
- [x] **AC-8.7**: Interaction history retrieved with pagination (newest first)
- [x] **AC-8.8**: Feedback summary aggregates counts by type

### Preference Management

- [x] **AC-8.9**: Set and remove explicit preferences
- [x] **AC-8.10**: Explicit preferences override learned ones
- [x] **AC-8.11**: Merged preferences fill gaps from learned when explicit is absent
- [x] **AC-8.12**: Preference validation (temperature range, max_tokens positive int)
- [x] **AC-8.13**: Preference lookup checks explicit → learned → default
- [x] **AC-8.14**: Preferences are key-value pairs in a flat dict

### Preference Learning

- [x] **AC-8.15**: Learn preferred model from usage patterns (most-used wins)
- [x] **AC-8.16**: Learning never overwrites explicit preferences
- [x] **AC-8.17**: Minimum evidence threshold prevents spurious inferences
- [x] **AC-8.18**: Confidence scores in [0, 1] stored per learned preference

### System Prompt Personalization

- [x] **AC-8.19**: `get_system_prompt_context()` returns personalization string
- [x] **AC-8.20**: Overridden learned preferences not duplicated
- [x] **AC-8.21**: Context includes display name, preferences, interaction stats

### Persistence & Snapshots

- [x] **AC-8.22**: Point-in-time preference snapshots with confidence scores
- [x] **AC-8.23**: Profiles + history persist to disk; survive restart

---

## 8. Module Files Under Test

| File | Lines | Purpose |
|------|-------|---------|
| `model_harness/user_profiles/dtos.py` | 363 | `UserProfile`, `InteractionRecord`, `PreferenceUpdate`, `ModelUsageStats`, `PreferenceSnapshot`, `FeedbackType`, `PreferenceCategory`, error hierarchy |
| `model_harness/user_profiles/profile_store.py` | 231 | `ProfileStore` — in-memory dict + JSON file persistence, CRUD, search by tag/name |
| `model_harness/user_profiles/interaction_history.py` | 330 | `InteractionHistory` — per-user ring buffer (deque), search, feedback aggregation, model stats, persistence |
| `model_harness/user_profiles/preference_learner.py` | 365 | `PreferenceLearner` — model affinity, response style, domain, temperature inference with configurable thresholds |
| `model_harness/user_profiles/system.py` | 600+ | `UserProfiles` — facade composing store + history + learner; implements `IUserProfiles` protocol |
| `model_harness/user_profiles/__init__.py` | 53 | Public API exports for the `user_profiles` package |

---

## 9. Architecture Compliance (MCP-Arc.md)

Phase 8 is designated as **in-process core** per the MCP-Arc.md architecture decision:

```
┌─────────────────────────────────────────────────────────────────────┐
│                    MODEL HARNESS CORE (Monolith)                     │
│                                                                     │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │              SHARED CORE SERVICES (in-process)                │   │
│  │  ┌────────────────────────────────────────────────────────┐  │   │
│  │  │ H8: User Profiles                                      │  │   │
│  │  │   ├── ProfileStore      (profile CRUD + JSON persist)  │  │   │
│  │  │   ├── InteractionHistory (ring buffer + feedback)      │  │   │
│  │  │   └── PreferenceLearner (model/style/domain/temp)      │  │   │
│  │  └────────────────────────────────────────────────────────┘  │   │
│  └──────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────┘
```

**Key compliance points verified by tests:**

1. ✅ **In-process, not MCP**: `UserProfiles` has no `connect_mcp_server()` or `list_resources()` methods
2. ✅ **DI-based plug-and-play**: Plugs into `ModelHarness` via `harness.use(up)`
3. ✅ **Protocol compliance**: Implements all 4 `IUserProfiles` protocol methods
4. ✅ **No external services**: Works fully offline (no network, no API keys)
5. ✅ **Composed subcomponents**: Facade pattern with 3 internal services

---

## 10. Command to Reproduce

```bash
# Phase 8 only
python -m pytest tests/test_phase8.py -v --tb=short

# Full suite (all phases)
python -m pytest tests/ -v --tb=short
```

---

*End of Phase 8 Test Guide.*
