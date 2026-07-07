# Phase 8 — User Personalization: Test Instructions

> **Module**: `model_harness.user_profiles`  
> **Architecture**: In-process core (per MCP-Arc.md)  
> **Test File**: `tests/test_phase8.py`  
> **Total Tests**: 104  

---

## 1. Prerequisites

### Environment

```bash
# Activate the project virtualenv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate
```

### Dependencies

All test dependencies are already in the project:

| Package   | Purpose                          |
|-----------|----------------------------------|
| `pytest`  | Test runner                      |
| `pytest-asyncio` | Async test support (mode=strict) |

No external API keys are required — all tests use mocked or in-memory storage.

---

## 2. Running the Tests

### Full Phase 8 Suite

```bash
python -m pytest tests/test_phase8.py -v --tb=short
```

**Expected result**: `104 passed in <2s`

### By Test Group

Each test class maps to a functional area. Run any subset:

```bash
# Profile CRUD (14 tests)
python -m pytest tests/test_phase8.py::TestProfileCRUD -v

# Profile Search & Tags (6 tests)
python -m pytest tests/test_phase8.py::TestProfileSearch -v

# Metadata Management (3 tests)
python -m pytest tests/test_phase8.py::TestProfileMetadata -v

# Interaction Recording (10 tests)
python -m pytest tests/test_phase8.py::TestInteractionRecording -v

# Model Usage Statistics (3 tests)
python -m pytest tests/test_phase8.py::TestModelUsageStats -v

# Preference Management (12 tests)
python -m pytest tests/test_phase8.py::TestPreferenceManagement -v

# Preference Learning (12 tests)
python -m pytest tests/test_phase8.py::TestPreferenceLearning -v

# System Prompt Personalization (8 tests)
python -m pytest tests/test_phase8.py::TestSystemPromptPersonalization -v

# Preference Snapshots (5 tests)
python -m pytest tests/test_phase8.py::TestPreferenceSnapshots -v

# Persistence (4 tests)
python -m pytest tests/test_phase8.py::TestPersistence -v

# Architecture Conformance (7 tests)
python -m pytest tests/test_phase8.py::TestArchitectureConformance -v

# Edge Cases (13 tests)
python -m pytest tests/test_phase8.py::TestEdgeCases -v

# Bulk & Performance (4 tests)
python -m pytest tests/test_phase8.py::TestBulkAndPerformance -v

# Harness Integration (3 tests)
python -m pytest tests/test_phase8.py::TestHarnessIntegration -v
```

### Performance Only

```bash
python -m pytest tests/test_phase8.py -v -k "latency or bulk or performance"
```

### Architecture Conformance Only

```bash
python -m pytest tests/test_phase8.py -v -k "Architecture or Conformance"
```

---

## 3. What Each Test Group Validates

### TestProfileCRUD (AC-8.1 through AC-8.4)
Validates the full create-read-update-delete lifecycle for user profiles.
- Profile creation with auto-generated defaults
- Duplicate user_id handling (upsert vs. error)
- Empty/invalid user_id rejection
- Profile retrieval (dict and object forms)
- Profile deletion and cascading cleanup

### TestProfileSearch (AC-8.1 cont.)
Validates tag-based and name-based search:
- Search by display name substring
- Search by tag
- Add/remove tags (deduplication, idempotent removal)

### TestProfileMetadata (AC-8.1 cont.)
Validates free-form metadata storage:
- Set/get metadata key-value pairs
- Default value when key is absent
- Overwrite behavior

### TestInteractionRecording (AC-8.5 through AC-8.8)
Validates interaction history tracking:
- Record interactions with full metadata
- Auto-incrementing interaction counters
- Feedback type validation
- History pagination
- Search by model / feedback type
- Clear history

### TestModelUsageStats
Validates aggregated usage analytics:
- Model usage frequency counting
- Average response time computation
- Favorite model detection
- Domain distribution

### TestPreferenceManagement (AC-8.9 through AC-8.14)
Validates explicit preference management:
- Set/get/remove preferences
- Preference validation (temperature range, max_tokens type)
- Explicit overrides learned preferences
- Merged preferences fill gaps correctly
- Operations on nonexistent user raise `UserNotFoundError`

### TestPreferenceLearning (AC-8.15 through AC-8.18)
Validates automatic preference inference:
- Learn model preference from interaction history
- Learn response style from feedback patterns
- Learn temperature/domain preferences
- Confidence scoring with evidence counts
- Feedback-weighted learning (positive vs. negative)
- Learned preferences do NOT override explicit ones
- Insufficient evidence → no update
- Repeated learning updates confidence scores

### TestSystemPromptPersonalization (AC-8.19 through AC-8.21)
Validates system prompt context generation:
- Empty user returns empty context
- Nonexistent user returns empty context
- Context includes display name, preferences, learned preferences
- Interaction count in context
- Overridden learned preferences excluded from context

### TestPreferenceSnapshots (AC-8.22, AC-8.23)
Validates point-in-time preference auditing:
- Snapshot creation captures merged preferences
- Explicit preferences have confidence = 1.0
- Learned preferences carry their computed scores
- Interaction count recorded
- Serialization round-trip

### TestPersistence
Validates disk-based profile and history persistence:
- Profiles survive restart (JSON files)
- Interaction history persists
- Explicit and learned preferences persist

### TestArchitectureConformance
Validates compliance with MCP-Arc.md:
- Slot name is `user_profiles` in harness DI
- `UserProfiles` is pluggable via `harness.use()` / `harness.remove()`
- Method signature matches `IUserProfiles` Protocol
- Implements all Protocol methods
- No external service/network dependency (in-process)
- Not exposed as MCP server
- Composes three sub-components (ProfileStore + InteractionHistory + PreferenceLearner)

### TestEdgeCases
Validates boundary and unusual conditions:
- Empty query/response strings
- Special characters in user_id
- Very long display names
- Ring buffer overflow (many interactions)
- Concurrent users (no cross-contamination)
- Serialization round-trips for all DTOs
- Status info, repr, export, list operations

### TestBulkAndPerformance
Validates performance characteristics:
- Bulk profile creation (100+ profiles)
- Bulk interaction recording (1000+ interactions)
- Preference lookup latency (< 5ms per lookup)
- Context generation latency (< 50ms)

### TestHarnessIntegration
Validates plug-and-play with the ModelHarness:
- `harness.use("user_profiles", ...)` / `harness.remove("user_profiles")`
- Harness capabilities reflect profiles module
- Interaction recording via harness facade

---

## 4. Acceptance Criteria Mapping

| AC ID    | Description                              | Test Class                        |
|----------|------------------------------------------|-----------------------------------|
| AC-8.1   | Create user profile                      | TestProfileCRUD                   |
| AC-8.2   | Retrieve user profile                    | TestProfileCRUD                   |
| AC-8.3   | Update user profile                      | TestProfileCRUD                   |
| AC-8.4   | Delete user profile                      | TestProfileCRUD                   |
| AC-8.5   | Record interaction                       | TestInteractionRecording          |
| AC-8.6   | Retrieve interaction history             | TestInteractionRecording          |
| AC-8.7   | Interaction counters                     | TestInteractionRecording          |
| AC-8.8   | Search/filter interactions               | TestInteractionRecording          |
| AC-8.9   | Set explicit preference                  | TestPreferenceManagement          |
| AC-8.10  | Get preference with default              | TestPreferenceManagement          |
| AC-8.11  | Remove preference                        | TestPreferenceManagement          |
| AC-8.12  | Validate preference values               | TestPreferenceManagement          |
| AC-8.13  | Explicit overrides learned               | TestPreferenceManagement          |
| AC-8.14  | Merged preferences                       | TestPreferenceManagement          |
| AC-8.8.15| Learn preferences from interactions      | TestPreferenceLearning            |
| AC-8.16  | Confidence scoring                       | TestPreferenceLearning            |
| AC-8.17  | Feedback-weighted learning               | TestPreferenceLearning            |
| AC-8.18  | Learned does not override explicit       | TestPreferenceLearning            |
| AC-8.19  | System prompt context (empty)            | TestSystemPromptPersonalization   |
| AC-8.20  | System prompt context (with prefs)       | TestSystemPromptPersonalization   |
| AC-8.21  | Excludes overridden learned              | TestSystemPromptPersonalization   |
| AC-8.22  | Preference snapshot                      | TestPreferenceSnapshots           |
| AC-8.23  | Persistence                              | TestPersistence                   |

---

## 5. Flake8 / Linting

```bash
# Check all Phase 8 source files
flake8 model_harness/user_profiles/ tests/test_phase8.py --max-line-length=120 --max-complexity=10
```

**Expected**: 0 violations.

---

## 6. Full Project Test Suite

To run all tests including Phase 8:

```bash
python -m pytest --tb=short -q
```

**Current state**:
- ✅ Phase 8: 104/104 passing
- ⚠️ Phase 3: 5 pre-existing failures (PlanningAgent/ReflectiveAgent — unrelated to Phase 8)
- ✅ All other phases: passing

---

## 7. Manual Smoke Test (Optional)

For a quick manual verification without pytest:

```bash
python -c "
from model_harness.user_profiles.system import UserProfiles

up = UserProfiles()
up.create_profile('test_user', display_name='Test User')
up.set_preference('test_user', 'temperature', 0.7)
up.record_interaction('test_user', query='Hello', response='Hi there!',
                      model_used='kimi-k2.7-code')

profile = up.get_profile('test_user')
print('Profile:', profile)

context = up.get_system_prompt_context('test_user')
print('Context:', context)

stats = up.get_model_usage_stats('test_user')
print('Stats:', stats)

print('✅ Phase 8 smoke test passed')
"
```

---

## 8. Interpreting Results

| Indicator | Meaning |
|-----------|---------|
| ✅ `104 passed` | All Phase 8 tests passing — module is production-ready |
| ⚠️ `N failed` | Some tests failing — check `--tb=long` for details |
| ❌ `ImportError` | Module structure issue — check `__init__.py` files exist |
| ❌ `FixtureError` | pytest-asyncio not installed or mode misconfigured |

---

## 9. Files Involved

| File | Lines | Purpose |
|------|-------|---------|
| `model_harness/user_profiles/__init__.py` | ~5 | Package init, exports |
| `model_harness/user_profiles/dtos.py` | ~361 | Data Transfer Objects |
| `model_harness/user_profiles/profile_store.py` | ~200 | Profile CRUD + persistence |
| `model_harness/user_profiles/interaction_history.py` | ~250 | Interaction tracking + ring buffer |
| `model_harness/user_profiles/preference_learner.py` | ~300 | Preference inference engine |
| `model_harness/user_profiles/system.py` | ~350 | UserProfiles facade (DI entrypoint) |
| `tests/test_phase8.py` | ~1420 | Full test suite (104 tests) |

---

## 10. After Testing

Once all tests pass:

1. Fill out `Phase-8-Test-Result.md` with actual results
2. Run `flake8` on the entire project to confirm no regressions
3. Commit with message: `feat(H8): User Personalization — 104/104 tests passing`

---

> **Phase 8 is complete when**: All 104 tests pass, flake8 is clean, and the test results have been recorded.
