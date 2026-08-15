# MCP Architecture: Single-Core + MCP Satellite Hybrid

> **Status**: Architectural Decision (Locked)  
> **Decision**: Phases 0–5 and 8 are an in-process monolithic core. Phases 6 (Skills) and 7 (Domains) are MCP satellite servers.
> **Implementation**: Client side implemented 2026-07-24 — `model_harness/mcp/` (JSON-RPC protocol core, stdio transport, `MCPClient`, fail-open registry bridge, skills/domains seams, `HarnessConfig.mcp_servers`). Deferred: SSE/HTTP transports and the satellite (server) side itself.

---

## Table of Contents

1. [Architecture at a Glance](#1-architecture-at-a-glance)
2. [Harness Phases and Their Nature](#2-harness-phases-and-their-nature)
3. [The MCP Protocol: Fit Assessment](#3-the-mcp-protocol-fit-assessment)
4. [Why the Core Stays In-Process](#4-why-the-core-stays-in-process)
5. [Where MCP Fits: Skills (H6) and Domains (H7)](#5-where-mcp-fits-skills-h6-and-domains-h7)
6. [The Recommended Architecture: Single-Core + MCP Satellites](#6-the-recommended-architecture-single-core--mcp-satellites)
7. [Plug-and-Play Matrix](#7-plug-and-play-matrix)
8. [Implementation Roadmap](#8-implementation-roadmap)
9. [Risks & Mitigations](#9-risks--mitigations)

---

## 1. Architecture at a Glance

| Component | Architecture | Rationale |
|-----------|-------------|-----------|
| Phases 0–5 + H8 | **Monolithic Core** with DI-based modularity | Tight coupling; shared state; sub-millisecond latency requirements |
| Phase 6 (Skills) | **MCP Satellite Servers** (one per skill group) | Naturally tool-shaped; benefits from isolation and independent deployment |
| Phase 7 (Domain Kits) | **MCP Resource Servers** | RAG knowledge is a classic MCP resource; compute-heavy indexing benefits from isolation |
| Phase 2 (Tool System) | **Core-internal, acts as MCP client** | Tool System connects *outward* to MCP servers — it is not a server itself |

---

## 2. Harness Phases and Their Nature

| Phase | Name | Nature | Core Dependency |
|-------|------|--------|-----------------|
| **H0** | Foundation | Architecture blueprint & interface contracts | None |
| **H1** | Provider Mesh | Model router: selects + calls AI providers | H0 |
| **H2** | Tool System | Tool registry + schema gen + sandboxed execution | H0 |
| **H3** | Agent Framework | ReAct reasoning loop + state machine | H2 (tools) |
| **H4** | Memory Systems | STM/MTM/LTM storage + vector retrieval | H3 |
| **H5** | Workflow Scheduler | DAG executor + cron triggers | H3, H4 |
| **H6** | Skills Library | Composable, versioned skill packages | H2, H4 |
| **H7** | Domain Adaptation | RAG, domain detection, prompt libraries | H4, H6 |
| **H8** | User Personalization | User profiles, preference learning | H4, H7 |

**Key observation**: Phases 0–5 form an inseparable functional core. The agent loop (H3) calls tools (H2) and the model (H1) on every reasoning cycle. Workflows (H5) orchestrate agents (H3) and memory (H4). These are layers of a single application, not independent services.

---

## 3. The MCP Protocol: Fit Assessment

### What MCP Is

MCP (Model Context Protocol) is Anthropic's open protocol for connecting AI models to external tools, resources, and prompts:

- **Client-Server**: The AI host is the client; tool providers are servers
- **Transport**: stdio (local) or SSE/HTTP (remote)
- **Primitives**: `tools` (callable functions), `resources` (readable data), `prompts` (templates)
- **Designed for**: Giving models access to external capabilities — file systems, databases, APIs

### What MCP Is NOT

- **NOT a service mesh**: No service discovery, load balancing, or circuit breaking
- **NOT an RPC framework**: No binary serialization, no streaming for large payloads
- **NOT a workflow engine**: No DAG execution, scheduling, or state machines
- **NOT a memory system**: No vector stores, no embedding pipelines, no tiered storage
- **NOT an agent framework**: No reasoning loops, planning, or self-reflection

### Bottom Line

MCP is designed for a **star topology**: one AI client connects to many tool servers. The harness core is a **layered stack** where each layer calls the one below it. Forcing internal layers to communicate via MCP would serialize every function call as JSON → network → JSON, adding 70–700ms of overhead to every agent task.

---

## 4. Why the Core Stays In-Process

### Latency Analysis

A single agent task (e.g., "review this code") goes through ~14 internal operations. In-process, these are function calls (microseconds). Over MCP, each becomes a network round-trip (5–50ms per hop):

| | In-Process | Via MCP (9 servers) |
|---|---|---|
| Internal calls per task | ~14 function calls | ~14 network round-trips |
| Overhead per call | ~0.001ms | 5–50ms |
| Total overhead | ~0.01ms | 70–700ms |

### Shared State Problem

Phases 3, 4, and 5 share **conversation context, agent state, and workflow state**. Splitting them forces one of:

- **Pass state by value** (serialize entire state on every call — enormous overhead)
- **Share via database** (distributed locking, consistency issues)
- **Sticky sessions** (defeats the purpose of independent services)

None of these are acceptable.

---

## 5. Where MCP Fits: Skills (H6) and Domains (H7)

### H6 — Skills Library: ✅ Excellent MCP Fit

Skills ARE tools in the MCP sense: named, parameterized, callable. Each skill category (code review, data analysis, summarization, etc.) is a natural MCP server boundary:

- Skills benefit from independent deployment (e.g., GPU-bound skills on a GPU machine)
- Skill versioning maps to MCP server versioning
- Process boundaries enforce skill isolation
- MCP's `list_tools` maps directly to skill discovery

### H7 — Domain Adaptation: ✅ Good MCP Fit

Domain knowledge maps cleanly to MCP primitives:

- Domain documents → MCP **resources** (`resources/list`, `resources/read`)
- Domain detection → MCP **tool** (`detect_domain(query) → domain_id`)
- Domain prompt libraries → MCP **prompts** (`prompts/list`, `prompts/get`)
- Each domain kit (CodeKit, LegalKit, etc.) is a natural server boundary
- RAG indexing is compute-intensive and benefits from isolated deployment

### H2 — Tool System: MCP Client, NOT Server

The Tool System sits inside the core and connects *outward* to MCP servers. It discovers tools from MCP servers at runtime and makes them available to the agent — but the registry, executor, and sandbox must be in-process for synchronous schema access and sub-millisecond tool execution.

---

## 6. The Recommended Architecture: Single-Core + MCP Satellites

```
┌─────────────────────────────────────────────────────────────────────┐
│                    BASE APPLICATION (Flask/FastAPI)                  │
│  REST / SSE / WebSocket endpoints                                   │
│  Authentication, rate limiting, request routing                     │
└───────────────────────────────┬─────────────────────────────────────┘
                                │
                                ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    MODEL HARNESS CORE (Monolith)                     │
│                                                                     │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────────────────┐  │
│  │  H1: Provider │  │  H3: Agent   │  │  H5: Workflow Scheduler   │  │
│  │  Mesh         │  │  Framework   │  │  (DAG + Cron + Event)     │  │
│  └──────┬───────┘  └──────┬───────┘  └─────────────┬─────────────┘  │
│         │                 │                        │                │
│         ▼                 ▼                        ▼                │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │              SHARED CORE SERVICES (in-process)                │   │
│  │  ┌──────────────┐  ┌──────────────┐  ┌────────────────────┐  │   │
│  │  │ H2: Tool     │  │ H4: Memory   │  │ H8: User Profiles  │  │   │
│  │  │ System       │  │ Systems      │  │                    │  │   │
│  │  │ (MCP Client) │  │ (STM+MTM+LTM)│  │                    │  │   │
│  │  └──────┬───────┘  └──────────────┘  └────────────────────┘  │   │
│  └─────────┼────────────────────────────────────────────────────┘   │
└────────────┼────────────────────────────────────────────────────────┘
             │
             │  MCP Protocol (stdio for local, SSE for remote)
             │
     ┌───────┼───────────────┬──────────────────┐
     ▼       ▼               ▼                  ▼
┌─────────┐ ┌──────────┐ ┌──────────┐    ┌──────────┐
│ MCP     │ │ MCP      │ │ MCP      │    │ MCP      │
│ H6:     │ │ H6:      │ │ H7:      │    │ H7:      │
│ code_   │ │ data_    │ │ CodeKit  │    │LegalKit  │
│ review  │ │ analysis │ │ (RAG)    │    │(RAG)     │
└─────────┘ └──────────┘ └──────────┘    └──────────┘
```

---

## 7. Plug-and-Play Matrix

The "plug-and-play" promise is delivered through two mechanisms:

### Within the Core (DI-Based Plug-and-Play)

```python
class ModelHarness:
    def __init__(
        self,
        provider_mesh: IProviderMesh,        # H1 (required)
        tool_system: IToolSystem,            # H2 (optional)
        agent_framework: IAgentFramework,    # H3 (optional)
        memory_systems: IMemorySystems,      # H4 (optional)
        workflow_scheduler: IWorkflowScheduler,  # H5 (optional)
        user_profiles: IUserProfiles,        # H8 (optional)
    ):
        ...
```

Modules can be added or removed at runtime via `harness.use()` and `harness.remove()`.

### Via MCP (True Remote Plug-and-Play)

```python
# Adding a new skill: deploy the MCP server, register its connection.
harness.connect_mcp(MCPConnection("code_review", transport="stdio",
                    command="python -m skills.code_review"))

# Adding a new domain: same pattern.
harness.connect_mcp(MCPConnection("codekit", transport="sse",
                    url="https://codekit.internal/mcp"))
```

### Matrix

| Feature | How It's "Plugged" | Hot-Swappable? |
|---------|-------------------|----------------|
| H1: New AI provider | Add to config YAML, reload | ✅ Yes (config watch) |
| H2: New tool (local) | `@tool_registry.register` decorator | ❌ Code deploy |
| H2: New tool (MCP) | Connect to MCP server | ✅ Yes |
| H3: New agent strategy | DI swap at startup | ❌ Restart |
| H4: New memory backend | DI swap at startup | ❌ Restart |
| H5: New workflow | POST to workflow API | ✅ Yes |
| H6: New skill | Deploy MCP server | ✅ Yes |
| H7: New domain kit | Deploy MCP server + index docs | ✅ Yes |
| H8: User preference | DB write | ✅ Yes |

---

## 8. Implementation Roadmap

### Phase 1: Core Monolith (Sprints 1–6)

Build H0-H5 + H8 as a single Python package with Protocol-based internal boundaries:

```
model_harness/
├── core/
│   ├── config.py
│   ├── harness.py          # ModelHarness (composer)
│   └── interfaces.py        # Protocol definitions & DTOs
├── provider_mesh/           # H1
├── tool_system/             # H2 (includes MCP client)
├── agent_framework/         # H3
├── memory_systems/          # H4
├── workflow_scheduler/      # H5
└── user_profiles/           # H8
```

**Key rule**: Each module communicates via Protocol interfaces, not direct imports. This delivers 90% of the plug-and-play benefit with 0% network overhead.

### Phase 2: MCP Skill Servers (Sprints 7–10)

Build H6 skill packages as independent MCP servers:

```
mcp_skills/
├── code_review/
│   └── server.py
├── data_analysis/
│   └── server.py
└── ...
```

### Phase 3: MCP Domain Servers (Sprints 11–14)

Build H7 domain kits as MCP servers exposing resources + prompts:

```
mcp_domains/
├── codekit/
│   ├── server.py
│   └── knowledge/
├── legalkit/
│   └── ...
└── ...
```

---

## 9. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| **Monolith becomes "big ball of mud"** | Medium | High | Strict Protocol interfaces; integration tests per boundary; architectural fitness functions in CI |
| **MCP servers add latency to tool calls** | Medium | Medium | Cache tool schemas locally; use stdio for local servers (sub-ms overhead); batch tool discovery |
| **MCP protocol changes break integrations** | Low | Medium | Pin MCP version; integration tests against SDK; abstract behind MCPClient adapter |
| **Skill servers need core state** | Medium | Medium | Design skills to be stateless; pass context in tool parameters; use LTM for persistence |
| **Debugging across MCP boundaries** | High | Medium | Structured logging with correlation IDs; OpenTelemetry tracing across MCP calls |
| **Skill server goes down** | Medium | High | Health checks; fallback to "skill unavailable" message; circuit breaker pattern |

---

> **Architecture locked**: 1 monolith + N skill/domain MCP servers. The core (H0-H5, H8) stays in-process. Skills (H6) and domains (H7) are MCP satellites.

---

## 10. Decision update (2026-08-15) — SkillDAG sidecar demoted to maintenance mode

The external SkillDAG sidecar (skilldag/integration.py, default off since
`.env` set `SKILLDAG_ENABLED=false`) is now formally in **maintenance
mode**:

- The A/B eval arms (`eval_results/ab_on_*` vs `ab_off_*`, 10-task
  real-model suite) showed **no pass-rate difference** (10/10 both arms;
  the on-arm averaged slightly more tokens).
- The sidecar added operational costs: cold-start embedding warm-up can
  blow the 5s search timeout on first call, mining needs a server-side
  LLM key, and the graph server is a separate repo to run.
- Model-visible skills now ship in-process: the `use_skill` tool +
  committed-skill catalog prompt section (§2.3 of
  `docs/plan/harness-architecture-opportunities-2026-08-15.md`) cover the
  discovery role, always warm, admission-gated.

**Keeping**: the fail-open integration code and its tests (the READ-path
enrichment block remains available for anyone running a sidecar), plus
the `WFStepType.SKILL` workflow step through the in-process skills
subsystem.

**Revisit only if** the graph grows a capability the registry cannot
express (e.g. conflict edges — could later become a `skill_conflicts`
catalog field), or the H6 skills satellite server (§4 of this arc) needs
a graph backend.

The H6/H7 MCP satellite servers remain the locked long-term direction;
nothing in this demotion changes the arc — the satellite decision was
already deferred pending this evidence.

---

## 11. SSE transport + first satellite live (2026-08-15, §3.3)

- **HTTP+SSE transport** (`mcp/sse_transport.py`): remote MCP servers
  connect via `{"transport": "sse", "url": "..."}` in
  `HARNESS_MCP_SERVERS` / the YAML `mcp_servers:` list (protocol
  2024-11-05 semantics: POST requests, SSE responses). Same interface,
  error taxonomy, and fail-open behavior as the stdio transport; the
  bridge picks the transport from the config. This unblocks hosted/
  remote servers where spawning local subprocesses is awkward (Fly.io).
- **H6 skills satellite** (`python -m model_harness.mcp.skills_server`):
  the first satellite of this arc. Serves the committed skill catalog
  (`skills_list`) and executes TOOL/COMPOSITE skills (`skill_execute`)
  through the same SkillLibrary/SkillExecutor as the core (admission
  gate included). AGENT/MEMORY skills need the full core harness and
  return a clear v1-scope error. Verified end-to-end by the offline
  subprocess tests in `tests/test_mcp_sse.py`.
