# Phase 6 — Skills Library: Test Suite & Validation Guide

> **Status**: Complete  
> **Test File**: `tests/test_phase6.py` (1,700 lines, 82 tests)  
> **Modules Under Test**: `model_harness/skills/` (dtos.py, registry.py, executor.py, system.py, builtins.py)  
> **PRD**: `guidance-library/Model-Harness_6-SKILLS-LIBRARY.md`  
> **Architecture**: `MCP-Arc.md` (Skills = in-process core, deployable as MCP satellites)

---

## 1. Test Suite Overview

| Section | Class | Tests | Acceptance Criteria |
|---------|-------|-------|---------------------|
| Skill Registration | `TestSkillRegistration` | 12 | AC-6.1, AC-6.2, AC-6.3, AC-6.4 |
| Skill Types | `TestSkillTypes` | 10 | AC-6.5, AC-6.6, AC-6.7, AC-6.8, AC-6.9 |
| Skill Composition | `TestComposition` | 5 | AC-6.10, AC-6.11, AC-6.12 |
| Versioning | `TestVersioning` | 5 | AC-6.13, AC-6.14, AC-6.15 |
| Security & Isolation | `TestSecurity` | 7 | AC-6.16, AC-6.17, AC-6.18 |
| Skill Execution | `TestSkillExecution` | 6 | AC-6.19, AC-6.20, AC-6.21 |
| Catalog & Discovery | `TestCatalogDiscovery` | 4 | AC-6.22, AC-6.23, AC-6.24 |
| Integration Handoff | `TestIntegration` | 11 | AC-6.25, AC-6.26 |
| DTOs & Serialization | `TestDTOs` | 12 | Enum & serialization roundtrips |
| Registry Persistence | `TestPersistence` | 3 | YAML persistence & catalog reload |
| Architecture Conformance | `TestArchitectureConformance` | 3 | MCP-Arc compliance |
| Edge Cases | `TestEdgeCases` | 7 | Boundary & negative tests |
| **Total** | | **82** | |

---

## 2. Prerequisites

```bash
# Activate virtual environment
venv\Scripts\activate          # Windows
source venv/bin/activate       # Linux/macOS

# Install test dependencies (if not already)
pip install pytest pytest-asyncio jinja2 pyyaml pyflakes flake8
```

> **Note**: `pyyaml` is required for skill YAML persistence tests (`TestPersistence`).
> `jinja2` is required for template rendering and injection-prevention tests (AC-6.17).

---

## 3. Running the Tests

### Full Suite

```bash
python -m pytest tests/test_phase6.py -v --tb=short
```

### By Test Class

```bash
# Skill registration & registry CRUD
python -m pytest tests/test_phase6.py::TestSkillRegistration -v

# All 4 skill types (TOOL, AGENT, COMPOSITE, MEMORY)
python -m pytest tests/test_phase6.py::TestSkillTypes -v

# Composition chains & depth limits
python -m pytest tests/test_phase6.py::TestComposition -v

# Version pinning, deprecation, rollback
python -m pytest tests/test_phase6.py::TestVersioning -v

# Sandbox, template injection, code signing
python -m pytest tests/test_phase6.py::TestSecurity -v

# Timeout, validation, execution lifecycle
python -m pytest tests/test_phase6.py::TestSkillExecution -v

# Built-in catalog & discovery
python -m pytest tests/test_phase6.py::TestCatalogDiscovery -v

# SkillLibrary facade & workflow integration
python -m pytest tests/test_phase6.py::TestIntegration -v

# DTOs & serialization roundtrips
python -m pytest tests/test_phase6.py::TestDTOs -v

# YAML persistence
python -m pytest tests/test_phase6.py::TestPersistence -v

# MCP-Arc architecture conformance
python -m pytest tests/test_phase6.py::TestArchitectureConformance -v

# Edge cases & boundary conditions
python -m pytest tests/test_phase6.py::TestEdgeCases -v
```

### Single Test

```bash
# Composition depth > 5 rejected
python -m pytest tests/test_phase6.py::TestComposition::test_ac6_11_depth_exceeded -v

# Template injection blocked ({{ 7*7 }} → literal)
python -m pytest tests/test_phase6.py::TestSecurity::test_ac6_17_template_injection_blocked -v

# Circular dependency detection
python -m pytest tests/test_phase6.py::TestComposition::test_ac6_12_circular_dependency_detection -v

# Timeout enforcement
python -m pytest tests/test_phase6.py::TestSkillExecution::test_ac6_21_timeout -v
```

### With Coverage (if pytest-cov installed)

```bash
python -m pytest tests/test_phase6.py -v \
  --cov=model_harness.skills \
  --cov-report=term-missing
```

---

## 4. Syntax & Import Validation

```bash
# Flake8 (style + complexity)
flake8 model_harness/skills --max-line-length=120
flake8 tests/test_phase6.py --max-line-length=120

# Pyflakes (logic errors, unused imports)
pyflakes model_harness/skills
pyflakes tests/test_phase6.py
```

---

## 5. Test-to-AC Mapping

### Skill Registration (AC-6.1 through AC-6.4)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_1_persist_and_reload` | AC-6.1 | Skill persists to YAML; reload after process restart returns identical definition |
| `test_ac6_1_register_returns_key` | AC-6.1 | `register()` returns `"{id}@{version}"` key |
| `test_ac6_2_multi_version_latest_resolution` | AC-6.2 | v1.0.0 + v1.1.0 both stored; `get(id)` without version returns latest |
| `test_ac6_2_version_ordering` | AC-6.2 | Semantic version sorting: 2.0.0 > 1.5.0 > 1.0.0 |
| `test_ac6_3_search_by_query_and_tags` | AC-6.3 | `search(query="code", tags=["review"])` returns skills matching BOTH criteria |
| `test_ac6_3_search_scoring` | AC-6.3 | Name match (+10) > description match (+5) > tag match (+3); zero-score excluded |
| `test_ac6_4_deregister_specific_version` | AC-6.4 | `deregister(id, version)` removes only that version; other versions remain |
| `test_ac6_4_deregister_all_versions` | AC-6.4 | `deregister(id)` removes all versions |
| `test_deregister_nonexistent_returns_false` | — | Deregistering nonexistent skill returns False |
| `test_get_nonexistent_returns_none` | — | Getting nonexistent skill returns None (not raise) |
| `test_get_required_raises` | — | `get_required()` raises `SkillNotFoundError` for missing skill |
| `test_get_versions` | — | `get_versions(id)` returns all registered versions sorted descending |

### Skill Types (AC-6.5 through AC-6.9)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_5_tool_skill_execution` | AC-6.5 | TOOL skill wraps Phase 2 tool; calls `tool_system.execute_tool()` with rendered args |
| `test_ac6_5_tool_skill_without_tool_system` | AC-6.5 | TOOL skill without tool_system → `SkillResult(success=False, error="Tool system not available")` |
| `test_ac6_6_agent_skill_execution` | AC-6.6 | AGENT skill creates Phase 3 agent with rendered `system_prompt_template` and tool set |
| `test_ac6_6_agent_skill_without_framework` | AC-6.6 | AGENT skill without agent_framework → graceful failure result |
| `test_ac6_7_composite_sequential` | AC-6.7 | COMPOSITE `sequential`: output of sub-skill A becomes input to sub-skill B |
| `test_ac6_8_composite_parallel` | AC-6.8 | COMPOSITE `parallel`: sub-skills run concurrently; both complete |
| `test_ac6_9_memory_skill_execution` | AC-6.9 | MEMORY skill queries Phase 4 `MemoryManager.recall()` with rendered `memory_query_template` |
| `test_ac6_9_memory_skill_without_memory` | AC-6.9 | MEMORY skill without memory_manager → graceful failure result |

### Skill Composition (AC-6.10 through AC-6.12)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_10_depth_three_chain` | AC-6.10 | Depth-3 chain (comp-0→comp-1→comp-2→leaf) executes correctly; all intermediate results passed |
| `test_ac6_11_depth_exceeded` | AC-6.11 | Depth-6 chain (6 nested composites) → `CompositionDepthExceededError` (max=5) |
| `test_ac6_12_circular_dependency_detection` | AC-6.12 | Skill X → Skill Y → Skill X → `CircularDependencyError` from `get_dependencies()` |
| `test_ac6_12_check_circular_dependency` | AC-6.12 | `check_circular_dependency()` returns True for cycle |
| `test_get_dependencies_no_cycle` | — | Transitive dependencies resolved without false cycle |

### Versioning (AC-6.13 through AC-6.15)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_13_version_pinning` | AC-6.13 | v1.0.0 and v1.1.0 both stored; explicit version returns correct definition |
| `test_ac6_14_deprecated_excluded_from_latest` | AC-6.14 | Deprecated version excluded from `get(id)` latest; available when explicitly requested |
| `test_ac6_14_deprecate_nonexistent_returns_false` | — | Deprecating nonexistent skill returns False |
| `test_ac6_15_rollback` | AC-6.15 | `rollback(id)` reverts to previous version; `get(id)` returns reverted version |
| `test_ac6_15_rollback_single_version_returns_none` | — | Rollback with only one version returns None |

### Security & Isolation (AC-6.16 through AC-6.18)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_16_tool_sandbox_enforced` | AC-6.16 | TOOL skill with `exec_python` routes through `tool_system` (sandbox is tool_system's responsibility) |
| `test_ac6_17_template_injection_blocked` | AC-6.17 | `{{ 7*7 }}` in user parameter rendered literally (Unicode marker escaping), not evaluated |
| `test_ac6_17_normal_template_rendering` | AC-6.17 | Normal `{{ name }}` rendering still works correctly |
| `test_ac6_17_empty_template` | AC-6.17 | Empty template string returns empty string |
| `test_ac6_18_signature_verification_valid` | AC-6.18 | Code-signed skill with matching SHA256 signature passes `verify_signature()` |
| `test_ac6_18_signature_tamper_detected` | AC-6.18 | Tampered skill after signing → `SkillSignatureError` |
| `test_ac6_18_unsigned_skill_passes` | AC-6.18 | Unsigned skill (no signature) passes verification |

### Skill Execution (AC-6.19 through AC-6.21)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_19_valid_execution` | AC-6.19 | Valid params → `SkillResult(success=True, output=...)` with correct metadata |
| `test_ac6_20_missing_required_param` | AC-6.20 | Missing required param → `SkillResult(success=False, error="Missing required parameter: ...")` |
| `test_ac6_20_optional_param_with_default` | AC-6.20 | Optional param without value uses default (no error) |
| `test_ac6_21_timeout` | AC-6.21 | `timeout_sec=1` exceeded → `SkillResult(success=False, error="Timeout after 1s")` |
| `test_execute_skill_not_found` | — | Executing nonexistent skill raises `SkillNotFoundError` |
| `test_execute_with_context_merge` | — | Context dict merged into params for template rendering |

### Catalog & Discovery (AC-6.22 through AC-6.24)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_22_list_by_type` | AC-6.22 | `list_skills(skill_type=TOOL)` returns only TOOL skills; `skill_type=AGENT` returns only AGENT skills |
| `test_ac6_23_builtin_catalog` | AC-6.23 | Built-in catalog includes: `code_review`, `summarizer`, `translator`, `data_analysis`, `debugger`, `file_organizer` |
| `test_ac6_23_builtin_count` | AC-6.23 | `register_builtin_skills()` returns count ≥ 6 |
| `test_ac6_24_custom_skill_immediately_searchable` | AC-6.24 | Custom skill registered → immediately searchable via query and tag (no restart) |

### Integration Handoff (AC-6.25, AC-6.26)

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac6_25_skill_library_facade` | AC-6.25 | `SkillLibrary.get_skill()` returns definitions with correct type and tools |
| `test_ac6_25_skill_library_list_skills` | AC-6.25 | `SkillLibrary.list_skills()` returns dicts for ISkillLibrary protocol |
| `test_ac6_25_skill_library_search` | AC-6.25 | `SkillLibrary.search()` returns SkillDefinition list |
| `test_ac6_25_skill_library_execute` | AC-6.25 | `SkillLibrary.execute_skill()` delegates to executor and returns SkillResult |
| `test_ac6_26_skill_via_context` | AC-6.26 | Skills referenced by ID, executed with context variables merged |
| `test_skill_library_register_custom` | — | `register_skill()` adds custom skill immediately |
| `test_skill_library_capabilities` | — | `capabilities` property returns dict with counts and subsystem availability |
| `test_skill_library_install_uninstall` | — | `install_skill()` / `uninstall_skill()` via ISkillLibrary protocol |
| `test_skill_library_deprecate_rollback` | — | `deprecate_skill()` / `rollback_skill()` delegate to registry |
| `test_skill_library_dependencies` | — | `get_dependencies()` delegates to registry |
| `test_skill_library_repr` | — | `repr()` includes class name and skill count |

### DTOs & Serialization

| Test Method | What It Validates |
|-------------|-------------------|
| `test_skill_type_enum_values` | All 4 `SkillType` values: tool, agent, composite, memory |
| `test_composition_logic_enum_values` | All 3 `CompositionLogic` values: sequential, parallel, conditional |
| `test_skill_parameter_to_dict_from_dict` | `SkillParameter` serialization roundtrip |
| `test_skill_definition_to_dict_from_dict` | `SkillDefinition` serialization roundtrip (all fields) |
| `test_skill_definition_from_dict_string_type` | `from_dict()` accepts string type → enum conversion |
| `test_skill_result_to_dict` | `SkillResult` serialization to dict |
| `test_skill_definition_compute_signature` | `compute_signature()` returns 64-char SHA256 hex |
| `test_skill_definition_compute_signature_excludes_signature_field` | Signature computation is stable regardless of `signature` field value |
| `test_skill_error_to_dict` | `SkillNotFoundError` serializes with `HarnessError` format (code, message, phase=H6) |
| `test_circular_dependency_error_message` | `CircularDependencyError` message contains cycle path nodes |
| `test_composition_depth_error_message` | `CompositionDepthExceededError` message contains depth and max values |

### Registry Persistence

| Test Method | What It Validates |
|-------------|-------------------|
| `test_persist_and_load_yaml` | Skill persists to `{id}@v{version}.yaml`; new registry instance loads it from disk |
| `test_load_catalog_empty_dir` | `load_catalog()` on empty directory returns 0 |
| `test_registry_count` | `count()` returns unique skill IDs; `total_versions()` returns all versions |

### Architecture Conformance (MCP-Arc.md)

| Test Method | What It Validates |
|-------------|-------------------|
| `test_no_mcp_imports_in_core_skill_modules` | `executor.py`, `registry.py`, `system.py` contain no `from mcp` or `MCPServer` imports for internal communication |
| `test_skill_library_implements_protocol` | `SkillLibrary` implements `ISkillLibrary` protocol from `interfaces.py` |
| `test_di_based_construction` | All dependencies (harness, tool_system, agent_framework, memory_manager) injected via constructor |

### Edge Cases

| Test Method | What It Validates |
|-------------|-------------------|
| `test_composite_with_no_subskills` | COMPOSITE with empty `sub_skills` executes successfully |
| `test_composite_parallel_with_failure` | PARALLEL: one sub-skill fails, others complete; all sub-results recorded |
| `test_agent_skill_with_examples` | AGENT skill with examples includes few-shot in prompt |
| `test_search_empty_registry` | Search on empty registry returns empty list |
| `test_search_no_match` | Search with no matching query returns empty list |
| `test_list_by_tag_empty` | `list_by_tag` on nonexistent tag returns empty |
| `test_list_skills_exclude_deprecated_by_default` | `list_skills()` excludes deprecated; `include_deprecated=True` includes them |

---

## 6. Mock Architecture

The test suite uses lightweight mock objects that satisfy the Protocol interfaces
from Phase 0 (`interfaces.py`). No real model API calls, tool executions, or
memory storage are performed.

| Mock | Implements | Role |
|------|-----------|------|
| `MockToolSystem` | `IToolSystem` (subset) | Returns configurable per-tool responses; tracks calls |
| `MockToolResult` | — | Tool result wrapper with `output`, `success`, `error` |
| `SlowToolSystem` | `MockToolSystem` | Delays response to test timeout enforcement |
| `MockAgentFramework` | `IAgentFramework` (subset) | Returns canned agent results; tracks created agents |
| `MockAgent` | — | Minimal agent with `agent_type` and `state.steps` |
| `MockMemoryManager` | `IMemorySystems` (subset) | Stores `remember()` calls; returns configurable `recall()` |

---

## 7. Helper Functions

| Helper | Purpose |
|--------|---------|
| `make_registry()` | Build a `SkillRegistry` with temp storage, no builtins |
| `make_executor(registry, **deps)` | Build a `SkillExecutor` with injected mocks and `max_depth=5` |
| `make_skill(id, name, ...)` | Build a `SkillDefinition` with sensible defaults and flexible kwargs |

---

## 8. Architecture Validation: In-Process Core + MCP Satellite Ready

> **Per `MCP-Arc.md` (Locked Architecture Decision)**:
> Phases 0–5 and 8 are in-process monolithic core. Phases 6 (Skills) and 7 (Domains)
> are MCP satellite servers. However, the in-process SkillLibrary communicates via
> direct function calls — it does not use MCP protocol internally. MCP transport
> is used only when skills are deployed as external satellite servers.

### Checklist — No Contradiction with Locked Architecture

| Requirement | Status | Evidence |
|-------------|--------|----------|
| In-process skill library for internal use | ✅ Pass | `SkillLibrary`, `SkillRegistry`, `SkillExecutor` are pure Python classes with no network/IPC boundaries. All calls are in-process function invocations. |
| H6 depends on H2 (Tools) and H4 (Memory) | ✅ Pass | `SkillExecutor.__init__()` accepts `tool_system` (Phase 2) and `memory_manager` (Phase 4) via DI. Tests confirm these are injected Protocol interfaces. |
| No MCP imports for internal communication | ✅ Pass | `test_no_mcp_imports_in_core_skill_modules` verifies zero `from mcp` or `MCPServer` references in executor, registry, or system modules. |
| DI-based plug-and-play | ✅ Pass | `SkillLibrary` accepts all dependencies via constructor injection. Implements `ISkillLibrary` Protocol from `interfaces.py`. |
| Ready for MCP satellite deployment | ✅ Pass | Skills are naturally tool-shaped (named, parameterized, callable). `SkillDefinition` maps cleanly to MCP `tools/list` + `tools/call`. MCP server wrapper would be a thin adapter around `SkillExecutor.execute()`. |
| Template injection prevention (AC-6.17) | ✅ Pass | `_render_template()` uses Unicode private-use-area markers to escape `{{`/`}}` in user-supplied parameter values before Jinja2 rendering, then restores literal delimiters after. |
| Code signing support (AC-6.18) | ✅ Pass | `SkillDefinition.compute_signature()` produces SHA256 over canonical field set (excluding `signature` field). `verify_signature()` detects tampering. |

### Conclusion

**Zero contradictions detected.** The Phase 6 implementation fully conforms to the
locked "Single-Core + MCP Satellites" architecture:

- **Core stays in-process**: All skill registration, search, execution, composition,
  and persistence operate via in-process async function calls.
- **Cross-phase integration via DI**: Tool System (H2), Agent Framework (H3), and
  Memory Systems (H4) are injected as Protocol interfaces — not MCP services.
- **MCP satellite readiness**: The in-process `SkillExecutor` can be wrapped by a
  thin MCP server adapter (future work) to deploy skills as external satellites.

---

## 9. Known Limitations

| Item | Status | Notes |
|------|--------|-------|
| MCP server adapter for skills | Not implemented | Skills are in-process only per current scope. MCP satellite deployment is documented in MCP-Arc.md Phase 2 (Sprints 7–10) but not yet built. |
| CONDITIONAL composition logic | Stub | `CompositionLogic.CONDITIONAL` falls back to sequential. Branch evaluation deferred. |
| `SkillAwareAgent` class | Not tested | PRD §3.5 defines `SkillAwareAgent` extending `ReflectiveAgent`. Not implemented in current scope; agents use `SkillLibrary.execute_skill()` instead. |
| Skill deprecation from YAML | Partial | `deregister()` and `deprecate()` update in-memory and optionally persist; YAML deprecation flag roundtrip not explicitly tested. |
| Network sandbox verification | Delegated | AC-6.16 verifies routing to `tool_system`; actual sandbox enforcement (no network, no file writes) is Phase 2's responsibility. |
| `file_organizer` built-in | Registered but untested | Registered via `register_builtin_skills()` as a COMPOSITE; its sub-skills (`list-files`, `categorize-files`, `move-files`) are not implemented. |

---

*End of Phase 6 Test Guide. See `Phase-6-Test-Result.md` for the latest run results.*
