# Model Harness — Phase 0: Foundation & Architecture Vision

> **Target Models**: `glm-5.2-code`, `kimi-k2.7-code`, `kimi-k2.7-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`
> **Status**: PRD — Conceptual / Blueprint
> **Dependencies**: Existing `Model-API.md` (V1.09)
> **Estimated Effort**: 1 sprint (purely documentation & design)
> **Phase Dependencies**: Phase 0 is root; all others depend on 0 or a descendant.

---

## 1. Problem Statement

Current AI model usage is **point-to-point**: a single prompt goes to a single model, producing a single response. There is no:
- **Orchestration** — ability to chain, route, or combine multiple models
- **Persistence** — memory across conversations, sessions, or domains
- **Tool use** — models cannot call external functions, APIs, or databases
- **Scheduling** — no timed or event-triggered execution
- **Personalization** — no user or domain adaptation

A **Model Harness** is needed: a middleware layer that wraps raw model APIs with intelligence, memory, tools, workflows, and scheduling.

---

## 2. Goals

| Goal | Description |
|------|-------------|
| **G1** | Unified interface over any OpenAI-compatible model provider |
| **G2** | Skill/tool registry — models can call registered functions |
| **G3** | Three-tier memory (short/medium/long-term) |
| **G4** | Single & multi-agent orchestration |
| **G5** | DAG-based workflow engine with branching |
| **G6** | Cron/event-driven scheduler |
| **G7** | Domain-specific knowledge packs |
| **G8** | User-specific profiling & personalization |
| **G9** | Observability, cost tracking, and safety guardrails |

---

## 3. High-Level Architecture

```
┌────────────────────────────────────────────────────────────┐
│                    User / Client Layer                     │
│  (REST / SSE / WebSocket / CLI)                           │
└──────────────────────────┬─────────────────────────────────┘
                           │
┌──────────────────────────▼─────────────────────────────────┐
│              Model Harness Core (this PRD series)         │
│                                                           │
│  ┌────────────┐  ┌──────────┐  ┌──────────────────────┐   │
│  │ Model      │  │ Skill    │  │ Memory Manager      │   │
│  │ Router     │  │ Registry │  │ STM │ MTM │ LTM     │   │
│  └────────────┘  └──────────┘  └──────────────────────┘   │
│                                                           │
│  ┌────────────┐  ┌──────────┐  ┌──────────────────────┐   │
│  │ Agent      │  │ Workflow │  │ Scheduler           │   │
│  │ Orchestrat.│  │ Engine   │  │ (cron / event)      │   │
│  └────────────┘  └──────────┘  └──────────────────────┘   │
│                                                           │
│  ┌────────────────┐  ┌────────────────────────────────┐      │
│  │ Domain Kits    │  │ User Profile Engine        │      │
│  └────────────────┘  └────────────────────────────────┘      │
└──────────────────────────┬─────────────────────────────────┘
                           │
┌──────────────────────────▼─────────────────────────────────┐
│              Provider Layer (OpenAI SDK)                  │
│  Kimi │ GLM │ MiniMax │ Qwen │ DeepSeek │ Custom         │
└────────────────────────────────────────────────────────────┘
```

---

## 4. Core Abstractions

### 4.1 `ModelRouter`
- Resolves `model_id` → provider + API key + base URL
- Supports fallback chains, load balancing, retry logic
- Wraps OpenAI-compatible streaming

### 4.2 `SkillRegistry`
- Registered `Callable` functions with JSON Schema descriptions
- Model calls skills via function-calling / tool-use protocol
- Skills can be: API calls, DB queries, code execution, file ops, search

### 4.3 `MemoryManager`
- **Short-Term (STM)**: In-memory conversation buffer — sliding window
- **Medium-Term (MTM)**: Session-scoped key-value store (Redis or in-memory dict)
- **Long-Term (LTM)**: Vector store (ChromaDB / FAISS) with semantic retrieval

### 4.4 `Agent`
- Reasoning loop: plan → act (call skills) → observe → reflect
- Supports ReAct, Plan-and-Solve, or custom strategies
- Can invoke sub-agents

### 4.5 `WorkflowEngine`
- DAG of steps, each step is a model call, skill call, or conditional branch
- Steps pass data via a shared context dictionary
- Parallel/sequential execution, retry policies

### 4.6 `Scheduler`
- Cron-expression based triggers
- Event-driven triggers (webhook, message queue, time)
- Queued execution with concurrency limits

### 4.7 `DomainKit`
- Pre-loaded skill bundles, prompt templates, and example data
- E.g., `CodeKit`, `LegalKit`, `MedicalKit`, `FinanceKit`

### 4.8 `UserProfile`
- Stores user preferences, model history, skill usage patterns
- Feeds into system prompts for personalization

---

## 5. Phasing Strategy (The Remaining PRDs)

| Phase | Name | Scope | Sprint Estimate |
|-------|------|-------|-----------------|
| 0 | **FOUNDATION** | Architecture, concepts, data model (this doc) | 1 |
| 1 | **PROVIDER-MESH** | Multi-provider routing, fallback, load balancing, A/B testing | 2–3 |
| 2 | **TOOL-SYSTEM** | Tool definition, registration, function-calling protocol, sandbox | 3 |
| 3 | **AGENT-FRAMEWORK** | ReAct agent loop, planning, state persistence, self-correction | 3–4 |
| 4 | **MEMORY-SYSTEMS** | STM/MTM/LTM implementations, vector store integration, embeddings | 3–4 |
| 5 | **WORKFLOW-SCHEDULER** | DAG execution, branching, cron/event/webhook triggers, human-gates | 3–4 |
| 6 | **SKILLS-LIBRARY** | Composable, versioned skill registry; tool/agent/composite skills | 3 |
| 7 | **DOMAIN-ADAPTATION** | RAG, domain detection, domain prompt libraries, knowledge indexing | 3–4 |
| 8 | **USER-PERSONALIZATION** | User profiles, preference learning, personal memory, custom skills | 3–4 |
| 9 | **OBSERVABILITY** | Logging, tracing, cost tracking, guardrails, safety | TBD |

---

## 6. Technology Choices (Locked)

| Component | Choice | Rationale |
|-----------|--------|-----------|
| **Runtime** | Python 3.11+ | Same stack as existing Kucatoo-Kimi-Code |
| **Framework** | Flask + async support | Existing codebase; can add Quart later |
| **Model SDK** | `openai` Python SDK | Already in use, supports all providers |
| **Vector Store** | ChromaDB (embedded) | Zero-infrastructure, good for MVP |
| **Session Store** | Redis (optional) or in-memory dict | Simple for dev, Redis for production |
| **Task Queue** | `APScheduler` + in-memory queue | Lightweight, no external broker needed |
| **Serialization** | JSON + Pydantic models | Type safety, validation |
| **Logging** | `structlog` + JSON output | Structured, easy to ingest |

---

## 7. Non-Goals (Explicitly Out of Scope for This Series)

- Training or fine-tuning models
- Building a model from scratch
- Multi-modal processing pipeline (image/audio/video — but skills can call external APIs)
- Realtime voice/streaming beyond SSE
- Blockchain, crypto, or distributed consensus

---

## 8. Key Design Decisions

### Decision 1: OpenAI-Compatible as Universal Protocol

**Chosen**: All providers speak OpenAI SDK wire protocol.  
**Rationale**: `openai` SDK abstracts provider differences. Function-calling is standardized.  
**Cost**: Some provider-specific features (e.g., GLM image input) need translation layers.

### Decision 2: Flat vs. Hierarchical Skill Registry

**Chosen**: Flat registry with tags/categories, not nested namespaces.  
**Rationale**: Simpler lookup, easier for models to discover. Hierarchical can be added later.

### Decision 3: Memory — Embeddings via Model API, Not Local

**Chosen**: Use the model provider's own embedding endpoint for LTM vectorization.  
**Rationale**: No additional embedding model to deploy; consistent quality.  
**Fallback**: `sentence-transformers` for offline use.

### Decision 4: Workflow as DAG, Not Pipeline

**Chosen**: Directed Acyclic Graph (DAG) allows branches, joins, parallel execution.  
**Rationale**: More expressive than linear pipelines. Still simple to define as JSON.

---

## 9. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Provider API changes break compatibility | Medium | High | Abstract behind adapter layer; integration tests per provider |
| Latency compounding across model chains | High | Medium | Streaming-first design; timeout policies; parallel execution |
| Vector store outgrows in-process memory | Medium | Medium | Design storage interface; swap ChromaDB for Pinecone/Qdrant later |
| Skill sandboxing (code execution risk) | High | Critical | Isolate skills in subprocess or Docker container; restrict system calls |
| Cost explosion from unbounded agent loops | Medium | High | Max-step limits per agent; budget tracking; human-in-the-loop checkpoints |

---

## 10. Acceptance Criteria

### Governance (Pre-Implementation)
- [ ] All stakeholders have reviewed and signed off on this architecture document
- [ ] Phase boundaries are clear and non-overlapping

### Architectural Completeness
- [ ] **AC-0.1**: All 8 core abstractions (ModelRouter, SkillRegistry, MemoryManager, Agent, WorkflowEngine, Scheduler, DomainKit, UserProfile) have documented interface contracts with method signatures
- [ ] **AC-0.2**: Phase dependency graph is acyclic — no phase depends on a later phase
- [ ] **AC-0.3**: Each phase has a distinct, non-overlapping scope statement with explicit "in scope" / "out of scope" boundaries
- [ ] **AC-0.4**: A developer new to the project can read Phase 0 and explain the system architecture in under 30 minutes

### Technology Stack Validation
- [ ] **AC-0.5**: `pip install -r requirements.txt` succeeds with pinned versions for all locked technology choices (Python 3.11+, Flask, openai SDK, ChromaDB, APScheduler, structlog, Pydantic)
- [ ] **AC-0.6**: A "hello world" harness script imports all core modules without error: `from model_harness import ModelHarness; h = ModelHarness(); print(h.status())`
- [ ] **AC-0.7**: All technology choices have documented fallback/migration paths (e.g., ChromaDB → Pinecone, Flask → Quart)

### Data Model & Contracts
- [ ] **AC-0.8**: `ModelConfig` Pydantic model validates all providers from `Model-API.md` V1.09 (kimi, glm, minimax, qwen, deepseek), including target model IDs: `glm-5.2-code`, `kimi-k2.7-code`, `kimi-k2.7-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`
- [ ] **AC-0.9**: `QueryRequest` and `QueryResponse` Pydantic models pass JSON Schema generation and are OpenAPI-documented
- [ ] **AC-0.10**: Error response format is standardized across all future phases: `{"error": {"code": "...", "message": "...", "phase": "..."}}`

### Governance & ADRs
- [ ] **AC-0.11**: All stakeholders have reviewed and signed off (name, date, approval recorded)
- [ ] **AC-0.12**: Architecture decision records (ADRs) exist for all 4 key design decisions (OpenAI-compatible protocol, flat skill registry, model-provided embeddings, DAG workflow)
- [ ] **AC-0.13**: Risk register is reviewed and each risk has an owner assigned
- [ ] **AC-0.14**: Phase 1 handoff document lists all interfaces Phase 1 must implement against

### Naming Consistency
- [ ] **AC-0.15**: Phasing table names match actual file names exactly (verified by automated check)
- [ ] **AC-0.16**: All cross-references between PRDs use correct file names and phase numbers

---

## 11. Next Steps

1. **Read Phase 1** → `Model-Harness_1-PROVIDER-MESH.md` (Multi-provider routing, fallback, load balancing, A/B testing)
2. Team assigns owners to each phase
3. Begin Phase 1 implementation once this document is approved and AC-0 checklist is complete
