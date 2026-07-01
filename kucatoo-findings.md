# Kucatoo-Kimi-Code Model Harness — PRD Review & Findings

> **Reviewer**: Technical Team Lead  
> **Date**: 2025-01-15  
> **Scope**: `Model-Harness_0` through `Model-Harness_8` + `Model-API.md` cross-reference  
> **Purpose**: Assess whether each PRD is individually **testable** and suitable for a **phased build** starting at Phase 0, specifically against the target model set: `glm-5.2-code`, `kimi-k2.7-code`, `kimi-k2.7-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`.

---

## 1. Executive Summary

### Overall Verdict: ✅ READY FOR PHASED BUILD (with corrections)

The 9-PRD series (Phase 0–8) is **architecturally sound, well-structured, and largely testable**. Each phase has explicit acceptance criteria (197 total ACs across the series), measurable success metrics, sprint-level implementation plans, and working code samples. The phasing dependency graph is acyclic (Phase 0→1→2→3→4→{5,6,7}→8).

**However**, there are **3 blocking model-registration issues**, **8 consistency defects**, and **5 code-level security/robustness bugs** that must be resolved before development begins.

---

## 2. Target Model Cross-Reference (⚠️ CRITICAL)

### 2.1 Requested Models vs. Registered Models

| Requested Model ID | Exists in `Model-API.md`? | Status | Impact |
|---|---|---|---|
| `kimi-k2.7-code` | ✅ Yes (`kimi-k2.7-code`) | **OK** | — |
| `deepseek-v4-pro` | ✅ Yes (`deepseek-v4-pro`) | **OK** | — |
| `glm-5.2-code` | ❌ No — only `GLM-5.2` exists | **BLOCKING** | PRDs reference `GLM-5.2` (non-code variant). A `glm-5.2-code` model ID is not registered. |
| `kimi-k2.7-highspeed` | ❌ No — only `kimi-k2.7-code` exists | **BLOCKING** | No high-speed Kimi variant registered. |
| `deepseek-v4-flash` | ❌ No — only `deepseek-v4-pro` exists | **BLOCKING** | No flash/fast DeepSeek variant registered. |

### 2.2 Resolution Required

**Option A** (Recommended): Add the three missing models to `Model-API.md` and `config.py`:
```python
"glm-5.2-code": {
    "label": "GLM 5.2 Code",
    "provider": "glm",
    "env_var": "GLM_API_KEY",
    "temperature": 0.2,
    "description": "Zhipu GLM 5.2 optimized for code generation",
},
"kimi-k2.7-highspeed": {
    "label": "Kimi K2.7 Highspeed",
    "provider": "kimi",
    "env_var": "MOONSHOT_API_KEY",
    "temperature": 1.0,
    "description": "Moonshot Kimi K2.7 low-latency variant",
},
"deepseek-v4-flash": {
    "label": "DeepSeek V4 Flash",
    "provider": "deepseek",
    "env_var": "DEEPSEEK_API_KEY",
    "temperature": 0.2,
    "description": "DeepSeek V4 fast/efficient variant",
},
```

**Option B**: Update PRDs to use only existing model IDs (`GLM-5.2`, `kimi-k2.7-code`, `deepseek-v4-pro`) and add MiniMax-M3 and qwen3.7-max to the routing mesh for completeness.

---

## 3. Per-Phase Testability Assessment

### Phase 0 — Foundation & Architecture

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 16 ACs | AC-0.5 through AC-0.10 are concrete and testable (pip install, import test, schema validation) |
| Implementation Plan | ⚠️ | 1 sprint estimate; no task-level breakdown (acceptable for a design doc) |
| Dependencies | ✅ | Explicitly depends on existing `Model-API.md` V1.09 |
| Code Examples | N/A | Architecture document — no code needed |
| Risk Register | ✅ | 5 risks with mitigations and owners assignable |

**⚠️ Defects Found:**
1. **Duplicate phasing table** (Section 5): Two overlapping phasing tables with conflicting entries. First table has "MODEL-ROUTER" and "SKILL-REGISTRY" (Phase 1–2); second table has "PROVIDER-MESH" and "TOOL-SYSTEM". Must consolidate.
2. **Broken cross-reference** (Section 11): References `Model-Harness_1-MODEL-ROUTER.md` but actual file is `Model-Harness_1-PROVIDER-MESH.md`. Appears twice — once in each phasing table's Next Steps.
3. **Duplicate Next Steps section**: Section 11 has two copies of the same steps with slight differences.

**Testable as PRD?** ✅ Yes — with cleanup of the duplicate tables and cross-reference fix.

---

### Phase 1 — Provider Mesh & Routing

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 23 ACs | Excellent specificity: AC-1.4 specifies "250 ± 15% requests", AC-1.20 "Routing decision overhead < 5ms" |
| Implementation Plan | ✅ 3 sprints | Clear task breakdown with owners (TL/Dev), hours, deliverables |
| Dependencies | ✅ | Depends on Phase 0 only |
| Code Examples | ✅ | Full strategy implementations (LeastCost, LeastLatency, FallbackChain), ProviderMesh, CostTracker, CircuitBreaker, HealthChecker |
| Success Metrics | ✅ | Quantified: "> 99% fallback", "30–50% cost reduction", "2× faster P50" |

**⚠️ Defects Found:**
4. **Malformed YAML config** (Section 4.1): Routing rules block is missing `- match:` keys and has broken YAML indentation. Budget section has duplicate `kimi-k2.7-code` entries where one should be a different model.
5. **Cost model table** (Section 6.1): Duplicate "Kimi k2.7 Code" row — one entry should likely be `deepseek-v4-pro` or `MiniMax-M3`.
6. **Cost tracker** uses `MODELS_CONFIG` global not defined in the PRD — needs to reference Phase 0's `ModelConfig`.
7. **AC-1.11**: Contains Chinese characters (`在此期间`) mixed with English — translation artifact.

**Testable as PRD?** ✅ Yes — with YAML fix and cost model correction.

---

### Phase 2 — Tool System & Function Calling

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 23 ACs | Outstanding: AC-2.12 "10 known Python sandbox escape vectors — all blocked", AC-2.15 "100 consecutive tool-call roundtrips" |
| Implementation Plan | ✅ 3 sprints | Detailed with 21 tasks across 3 sprints |
| Dependencies | ✅ | Depends on Phase 0 only |
| Code Examples | ✅ | Complete: ToolSpec, ToolRegistry with decorator, schema generator, ToolExecutor with timeout/sandbox, ToolCallHandler, built-in tools, versioning |
| Security Architecture | ✅ | 4-layer sandbox model, dangerous operations table |

**⚠️ Defects Found:**
8. **Missing `Union` import**: `_type_to_schema` references `Union` for Optional handling but never imports it from `typing`.
9. **Sandbox execution**: Uses `ThreadPoolExecutor` with `exec()` — while restricted builtins are defined, this is not a true sandbox. The PRD itself acknowledges OS-level isolation as "Future". AC-2.11 claims "no network, restricted builtins, memory limit 256MB, CPU time limit 10s" — the code sample doesn't enforce memory/CPU limits (only timeout). **Gap between AC and implementation.**

**Testable as PRD?** ✅ Yes — add `Union` import; reconcile AC-2.11 with actual sandbox capabilities or add `resource` module usage.

---

### Phase 3 — Agent Framework

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 21 ACs | Good coverage: state transitions, self-correction rate ≥70%, max_steps budget enforcement |
| Implementation Plan | ✅ 4 sprints | 20 tasks; includes benchmark suite and hardening sprint |
| Dependencies | ✅ | Depends on Phase 2 (Tool System) |
| Code Examples | ✅ | Full implementations: BaseAgent, ReActAgent, PlanningAgent, ReflectiveAgent, AgentRegistry |

**⚠️ Defects Found:**
10. **`ReflectiveAgent.run()`** references `self.state` before it's initialized in the method (line ~430): `context=[s.thought for s in self.state.steps] if self.state else None` — `self.state` is set to `AgentState(goal=goal)` early, but the inline reference on the same line could cause issues if `run()` is called re-entrantly. Minor.
11. **`PlanningAgent._think()`** override calls `self.harness.query()` with `tools=tools or None` — inconsistent with parent class which uses `tools=tools`. Should use `tools=[]` consistently.
12. **Agent config YAML** (Section 4.1) references `model_id: "deepseek-v4-pro"` and `model_id: "GLM-5.2"` — case inconsistency (`GLM-5.2` vs `glm-5.2` vs `glm-5.2-code`).

**Testable as PRD?** ✅ Yes — minor fixes needed.

---

### Phase 4 — Memory Systems (STM/MTM/LTM)

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 23 ACs | Strong metrics: precision@5 > 85%, write latency p99 < 50ms STM / < 200ms MTM / < 500ms LTM, token savings ≥60% |
| Implementation Plan | ✅ 4 sprints | 20 tasks; includes token savings analysis and benchmarks |
| Dependencies | ✅ | Depends on Phase 3 (Agent Framework) |
| Code Examples | ✅ | Complete: MemoryItem, MemoryStore ABC, STMStore (ring buffer), MTMStore (SQLite + embeddings), LTMStore (vector + summarization), EmbeddingProvider (3-tier fallback), MemoryManager orchestrator |
| Architecture | ✅ | Clean three-tier design with pluggable embedding provider |

**⚠️ Defects Found:**
13. **LTMStore** is labeled "ChromaDB / FAISS" in Phase 0 architecture but implemented as in-memory dict + JSON file persistence. **No ChromaDB integration** — gap between architecture promise and implementation. AC-4.11 references "1536-dim embedding" and "ChromaDB" but code uses simple dict.
14. **EmbeddingProvider** `RemoteEmbeddingEngine` uses `OPENAI_API_KEY` — but the system is built on Kimi/GLM/DeepSeek providers. Should use the harness's own embedding endpoint (per Phase 0 Decision 3: "Use the model provider's own embedding endpoint for LTM vectorization").

**Testable as PRD?** ✅ Yes — but ChromaDB integration should be added to match ACs, or ACs should be softened to match the dict-based implementation. Embedding provider should use existing provider APIs.

---

### Phase 5 — Workflow Engine & Scheduler

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 24 ACs | Comprehensive: DAG correctness, circular dependency detection, parallel step timing, cron drift <1s, human-gate timeout |
| Implementation Plan | ✅ 4 sprints | 21 tasks with E2E test scenarios |
| Dependencies | ✅ | Depends on Phase 3 (Agent) and Phase 4 (Memory) |
| Code Examples | ✅ | Full: WorkflowDefinition, WorkflowStep, StepType enum, WorkflowExecutor with DAG runner, WorkflowScheduler with cron/webhook, YAML DSL, API endpoints |

**⚠️ Defects Found (CRITICAL):**
15. **`_pending_approvals: dict = {}`** is defined as a **class-level attribute** (line ~520). This means all WorkflowExecutor instances share the same approval dict — a **shared mutable state bug** that would cause cross-workflow approval interference. Must be an instance attribute in `__init__`.
16. **`_execute_condition_step`** uses `eval()` (line ~335): `result = eval(condition_result, {"__builtins__": {}}, ctx.variables)`. While `__builtins__` is stripped, `eval()` with partially controlled globals is still exploitable (e.g., via `().__class__.__bases__[0].__subclasses__()`). **Security risk**. Should use `ast.literal_eval()` or a safe expression evaluator like `simpleeval` library.

**Testable as PRD?** ✅ Yes — but fixes #15 and #16 are **mandatory before implementation**.

---

### Phase 6 — Skills Library

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 26 ACs | Thorough: skill types, composition depth limits, circular dependency detection, versioning isolation, sandbox enforcement |
| Implementation Plan | ✅ 3 sprints | 18 tasks with built-in skill development |
| Dependencies | ✅ | Depends on Phase 4 (Memory) and Phase 2 (Tools) |
| Code Examples | ✅ | SkillDefinition, SkillParameter, SkillRegistry, SkillExecutor (4 skill types), built-in YAML catalog, SkillAwareAgent |
| Built-in Catalog | ✅ | code-reviewer, summarizer, data-analyst, file-organizer with full YAML definitions |

**⚠️ Defects Found:**
17. **`SkillExecutor._execute_agent_skill`** calculates `max_steps=skill.timeout_sec // 10` — this conflates seconds with steps. A 60s timeout becomes 6 max_steps, which may be too few for complex agent tasks. Should be a separate `max_steps` field on SkillDefinition.
18. **Missing `asyncio` import** in SkillExecutor's `_execute_composite_skill` — uses `asyncio.gather` without importing asyncio at module level in the executor scope.

**Testable as PRD?** ✅ Yes — minor fixes.

---

### Phase 7 — Domain Adaptation

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 23 ACs | Good: domain detection accuracy ≥90%, RAG precision@5 with MRR≥0.85, retrieval latency <200ms, prompt injection defense |
| Implementation Plan | ✅ 4 sprints | 19 tasks; includes incremental KB updates and confidence calibration |
| Dependencies | ✅ | Depends on Phase 4 (Memory/LTM) and Phase 6 (Skills) |
| Code Examples | ✅ | DomainDefinition, DomainDetector (keyword + embedding), DocumentIngester with chunking, KnowledgeBase with RAG, DomainAwareAgent |

**⚠️ Defects Found:**
19. **`KnowledgeBase.build_index()`** uses `asyncio.new_event_loop()` inside a **synchronous method** (line ~380). If called from within an async context (which it likely will be, given the harness is async-first), this will fail or cause event loop conflicts. Should be `async def build_index()`.
20. **Domain config YAML** (Section 3.5) references domains like `database` and `frontend` in ACs (AC-7.1, AC-7.2) but the built-in `DOMAINS` dict only defines `software_engineering`, `data_science`, and `devops`. **AC-test mismatch** — the test queries reference domains that don't exist in the config.

**Testable as PRD?** ✅ Yes — add missing domain definitions to match ACs, or update ACs to match defined domains.

---

### Phase 8 — User Personalization

| Criterion | Score | Notes |
|---|---|---|
| Acceptance Criteria | ✅ 27 ACs | Comprehensive: profile CRUD, preference learning convergence, personal skill isolation, GDPR compliance, A/B testing |
| Implementation Plan | ✅ 4 sprints | 21 tasks including privacy controls and feedback UI |
| Dependencies | ✅ | Depends on Phase 4 (Memory), Phase 6 (Skills), Phase 7 (Domain) |
| Code Examples | ✅ | UserPreferences, UserProfile, UserProfileManager, PreferenceLearner (rating + correction + behavior), PersonalSkillManager, PersonalizedAgent, UsageAnalytics, PrivacyManager |
| Privacy/Ethics | ✅ | GDPR/CCPA compliance section, data retention, export/delete APIs |

**⚠️ Defects Found:**
21. **`PreferenceLearner.learn_from_correction`** references `current_depth` variable (line ~445) that is assigned from `profile.preferences.detail_level` but used after the `if/elif` block incorrectly — the variable could be stale if `detail_level` was already changed. Logic bug.
22. **Model capability mapping table** (Section 8.2) has **duplicate entries**: "Agent creativity (Phase 3) | Kimi k2.7 Code" appears twice, and "Natural conversation | Kimi k2.7 Code" appears twice.
23. **`PersonalizedAgent.run()`** references `step` after the `async for` loop (line ~615): `if step and step.status in ("completed", "failed"):` — `step` may not be defined if the generator was empty. Should capture the last step explicitly.

**Testable as PRD?** ✅ Yes — with minor logic fixes.

---

## 4. Cross-Phase Consistency Analysis

### 4.1 Dependency Graph (Verified Acyclic)

```
Phase 0 (Foundation)
  ├── Phase 1 (Provider Mesh) ──────────────────────────── depends on 0
  ├── Phase 2 (Tool System) ────────────────────────────── depends on 0
  │     └── Phase 3 (Agent Framework) ─────────────────── depends on 2
  │           ├── Phase 4 (Memory Systems) ────────────── depends on 3
  │           │     ├── Phase 5 (Workflow Engine) ─────── depends on 3, 4
  │           │     ├── Phase 6 (Skills Library) ──────── depends on 4, 2
  │           │     │     └── Phase 7 (Domain Adapt.) ─── depends on 4, 6
  │           │     │           └── Phase 8 (User Pers.) ─ depends on 4, 6, 7
  │           │     └── (Phase 5 also depends on 3)
```

✅ **Acyclic**: No circular dependencies. Critical path is 0→1→2→3→4. Phases 5–8 can partially parallelize after Phase 4.

### 4.2 Interface Contract Consistency

| Interface | Defined In | Consumed By | Consistent? |
|---|---|---|---|
| `ModelHarness.query()` | Phase 0 | 1, 2, 3, 4, 5, 6, 7, 8 | ✅ |
| `ToolRegistry` / `ToolExecutor` | Phase 2 | 3, 5, 6, 7 | ✅ |
| `AgentRegistry` / `BaseAgent` | Phase 3 | 4, 5, 6, 7, 8 | ✅ |
| `MemoryManager` / `MemoryStore` | Phase 4 | 5, 6, 7, 8 | ✅ |
| `SkillRegistry` / `SkillDefinition` | Phase 6 | 7, 8 | ✅ |
| `ModelConfig` (from `Model-API.md`) | Phase 0 | 1 | ✅ |

### 4.3 Model ID Consistency Issues

| Where | Reference | Expected (from `Model-API.md`) | Issue |
|---|---|---|---|
| Phase 1 YAML | `kimi-k2.7-code` | `kimi-k2.7-code` | ✅ Match |
| Phase 1 YAML | `GLM-5.2` | `GLM-5.2` | ✅ Match |
| Phase 3 YAML | `deepseek-v4-pro` | `deepseek-v4-pro` | ✅ Match |
| Phase 3 YAML | `GLM-5.2` (mixed case) | `GLM-5.2` | ⚠️ Case must be exact |
| Phase 4 config | `GLM-5.2` | `GLM-5.2` | ✅ Match |
| All phases header | "GLM 5.2" / "DeepSeek V4 Pro" / "Kimi 2.7 Code" | `GLM-5.2` / `deepseek-v4-pro` / `kimi-k2.7-code` | ⚠️ Display names ≠ model_id |

---

## 5. Summary Scoreboard

| Phase | Title | Testable? | ACs | Blockers | Severity |
|---|---|---|---|---|---|
| 0 | Foundation | ✅ Yes | 16 | Duplicate phasing table, broken cross-ref | Low |
| 1 | Provider Mesh | ✅ Yes | 23 | Malformed YAML config, dup cost rows | Low |
| 2 | Tool System | ✅ Yes | 23 | Missing import, AC-2.11 gap | Low-Med |
| 3 | Agent Framework | ✅ Yes | 21 | Minor state init, case inconsistency | Low |
| 4 | Memory Systems | ✅ Yes | 23 | No ChromaDB (dict only), wrong embedder key | Medium |
| 5 | Workflow Engine | ✅ Yes | 24 | **Shared mutable state bug**, **eval() security risk** | **High** |
| 6 | Skills Library | ✅ Yes | 26 | max_steps calc, missing import | Low |
| 7 | Domain Adaptation | ✅ Yes | 23 | sync/async event loop conflict, AC-domain mismatch | Medium |
| 8 | User Personalization | ✅ Yes | 27 | Logic bug, duplicate table entries, undefined var | Low-Med |
| **Total** | | | **197** | **3 Blocking, 8 Consistency, 5 Code bugs** | |

---

## 6. Recommendations

### 6.1 Before Starting Phase 0 Implementation
1. **Resolve model registration** (Section 2.2 above) — add `glm-5.2-code`, `kimi-k2.7-highspeed`, `deepseek-v4-flash` to `Model-API.md` or update PRDs to match existing models
2. **Fix Phase 0** duplicate phasing table and broken cross-reference to `MODEL-ROUTER.md`
3. **Fix Phase 1** YAML config (broken routing rules, duplicate budget entries)
4. **Fix Phase 5** `_pending_approvals` class-level bug and replace `eval()` with `ast.literal_eval()` or `simpleeval`

### 6.2 During Implementation
5. Add `resource` module CPU/memory limits to Phase 2 sandbox to satisfy AC-2.11
6. Integrate ChromaDB for Phase 4 LTM to satisfy AC-4.11, or downgrade AC to match dict-based LTM
7. Make Phase 7 `KnowledgeBase.build_index()` async to avoid event loop conflicts
8. Add missing domain definitions (`database`, `frontend`) to Phase 7 to match AC-7.1/AC-7.2

### 6.3 Build Sequence Recommendation

```
Sprint 1-2:  Phase 0 (Foundation) + Model-API.md model registration fix
Sprint 3-5:  Phase 1 (Provider Mesh)
Sprint 6-8:  Phase 2 (Tool System)
Sprint 9-12: Phase 3 (Agent Framework)
Sprint 13-16: Phase 4 (Memory Systems)
───────────── Critical path complete; parallelize below ─────────────
Sprint 17-20: Phase 5 (Workflow Engine) ─┐
Sprint 17-19: Phase 6 (Skills Library) ──┤── Can overlap
Sprint 20-23: Phase 7 (Domain Adaptation)─┘
Sprint 24-27: Phase 8 (User Personalization)
──────────────────────────────────────────────────────────────────────
Total: ~27 sprints (~54 weeks / ~13 months)
```

---

## 7. Individual PRD Verdict Summary

| # | Phase | Verdict | Confidence |
|---|---|---|---|
| 0 | Foundation | ✅ **Testable** — fix duplicate tables | High |
| 1 | Provider Mesh | ✅ **Testable** — fix YAML | High |
| 2 | Tool System | ✅ **Testable** — add import, align sandbox AC | High |
| 3 | Agent Framework | ✅ **Testable** — minor fixes | High |
| 4 | Memory Systems | ✅ **Testable** — integrate ChromaDB or soften AC | Medium-High |
| 5 | Workflow Engine | ✅ **Testable** — **mandatory bug fixes** | Medium (must fix #15, #16) |
| 6 | Skills Library | ✅ **Testable** — minor fixes | High |
| 7 | Domain Adaptation | ✅ **Testable** — fix async, add domains | Medium-High |
| 8 | User Personalization | ✅ **Testable** — fix logic bugs | High |

**Bottom Line**: All 9 PRDs are individually testable and form a coherent phased build. The 3 model-registration gaps (`glm-5.2-code`, `kimi-k2.7-highspeed`, `deepseek-v4-flash`) are the only true blockers. Everything else is fixable defects within each sprint's effort estimate.

---

*End of Findings — Kucatoo-Kimi-Code Model Harness PRD Review*
