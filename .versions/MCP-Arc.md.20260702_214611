# MCP Architecture Analysis: Model-Harness as Plug-and-Play MCP Servers

> **Author**: Senior Technical Team Lead  
> **Date**: 2026-07-01  
> **Status**: Architectural Recommendation  
> **Decision**: **DO NOT build each harness phase as a separate MCP server.** Use a **Single-Core + MCP Satellite** hybrid instead.

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [What Each Harness Phase Actually Does](#2-what-each-harness-phase-actually-does)
3. [The MCP Protocol: What It Is and Isn't](#3-the-mcp-protocol-what-it-is-and-isnt)
4. [Analysis: Phase-by-Phase MCP Viability](#4-analysis-phase-by-phase-mcp-viability)
5. [The Dependency Web: Why Separation Breaks Everything](#5-the-dependency-web-why-separation-breaks-everything)
6. [Recommended Architecture: Single-Core + MCP Satellites](#6-recommended-architecture-single-core--mcp-satellites)
7. [What "Plug-and-Play" Actually Means Here](#7-what-plug-and-play-actually-means-here)
8. [Implementation Roadmap](#8-implementation-roadmap)
9. [Risks & Mitigations](#9-risks--mitigations)
10. [Final Verdict](#10-final-verdict)

---

## 1. Executive Summary

### The Question

> "Would it make sense to build Model-Harness_0 through Model-Harness_8 as separate MCP servers (0 through 8), with a flexible base app using plug-and-play architecture?"

### The Short Answer

**No — but the instinct is half-right.** 

Nine separate MCP servers would create a brittle, high-latency, debug-nightmare distributed system where every internal function call becomes a network round-trip. However, **Phases 6 (Skills Library) and 7 (Domain Adaptation) are natural MCP boundaries**, and Phase 2 (Tool System) should be an **MCP client**, not a server.

### The Recommendation

| Component | Architecture | Rationale |
|-----------|-------------|-----------|
| Phases 0–5 | **Monolithic Core** with internal DI-based modularity | Tight coupling; shared state; in-process latency requirements |
| Phase 6 (Skills) | **MCP Satellite Servers** (one per skill group) | Naturally tool-shaped; benefits from isolation and remote deployment |
| Phase 7 (Domain Kits) | **MCP Resource Servers** | RAG knowledge is a classic MCP resource |
| Phase 8 (User Profiles) | **Core-internal** with optional MCP resource endpoint | Profiles are read-heavy config, not tools |

---

## 2. What Each Harness Phase Actually Does

Before analyzing MCP fit, let's be precise about what each phase is:

| Phase | Name | Nature | Core Dependency |
|-------|------|--------|-----------------|
| **H0** | Foundation | Architecture blueprint & interface contracts | None |
| **H1** | Provider Mesh | Model router: selects + calls AI providers | H0 |
| **H2** | Tool System | Tool registry + schema gen + sandboxed execution | H0 |
| **H3** | Agent Framework | ReAct reasoning loop + state machine | H2 (tools) |
| **H4** | Memory Systems | STM/MTM/LTM storage + vector retrieval | H3 (agent uses memory) |
| **H5** | Workflow Scheduler | DAG executor + cron triggers | H3, H4 |
| **H6** | Skills Library | Composable, versioned skill packages | H2 (tool system), H4 |
| **H7** | Domain Adaptation | RAG, domain detection, prompt libraries | H4 (LTM), H6 |
| **H8** | User Personalization | User profiles, preference learning | H4, H6, H7 |

### The Critical Observation

Phases 0–5 form an **inseparable functional core**. You cannot run an agent (H3) without tools (H2). You cannot run workflows (H5) without agents (H3) and memory (H4). The Provider Mesh (H1) is the bottom layer everything else sits on. These are not independent services — they are **layers of the same application**.

---

## 3. The MCP Protocol: What It Is and Isn't

### What MCP Is

MCP (Model Context Protocol) is Anthropic's open protocol for connecting AI models to external tools, resources, and prompts. Key characteristics:

- **Client-Server**: The AI host (e.g., Claude Desktop) is the client; tool providers are servers
- **Transport**: stdio (local) or SSE/HTTP (remote)
- **Primitives**: `tools` (callable functions), `resources` (readable data), `prompts` (templates)
- **Designed for**: Giving models access to external capabilities — file systems, databases, APIs, web search

### What MCP Is NOT

- **NOT a service mesh**: No service discovery, load balancing, or circuit breaking
- **NOT an RPC framework**: No binary serialization, no streaming responses for large payloads
- **NOT a workflow engine**: No DAG execution, no scheduling, no state machines
- **NOT a memory system**: No vector stores, no embedding pipelines, no tiered storage
- **NOT an agent framework**: No reasoning loops, no planning, no self-reflection

### The Mismatch

MCP is designed for a **star topology**: one AI client connects to many tool servers. The Model Harness is a **layered stack** where each layer calls the one below it. Forcing layers to communicate via MCP would mean:

```
Agent (H3) --MCP--> Tool System (H2) --MCP--> Provider Mesh (H1) --HTTP--> External APIs
```

Every internal function call becomes: JSON serialize → HTTP POST → JSON deserialize → execute → JSON serialize → HTTP response → JSON deserialize. For an agent loop that might call tools 5–10 times per task, this latency compounds catastrophically.

---

## 4. Analysis: Phase-by-Phase MCP Viability

### H0 — Foundation: ❌ NOT an MCP server

**What it is**: Architecture documents, interface contracts, data model definitions. Pure design artifact — nothing to deploy.

**MCP fit**: None. You can't serve interface contracts over MCP. This is a blueprint, not a service.

---

### H1 — Provider Mesh: ❌ NOT an MCP server

**What it is**: A routing layer that selects which AI provider to call, manages fallback chains, tracks cost, and load-balances. It **is** the model caller.

**MCP fit**: None. MCP is for tools *exposed to models*. The Provider Mesh calls models — it sits on the other side of the relationship. Making this an MCP server would mean the Agent calls the Mesh via MCP, which then calls models via HTTP. That's an extra serialization hop for the most latency-sensitive path in the system.

**Verdict**: Must be in-process. This is the central nervous system.

---

### H2 — Tool System: ⚠️ MCP CLIENT (not server)

**What it is**: A registry of callable functions with JSON Schema definitions, a sandboxed executor, and a result injector that formats tool outputs back into the conversation.

**The Twist**: This is the most interesting case. The Tool System should be an **MCP client** — it connects to external MCP servers to discover and execute tools. But the Tool System itself (registry, executor, sandbox) must remain in-process because:

- The Agent (H3) calls the Tool System on every reasoning cycle
- Tool schemas must be available synchronously for model API calls
- Tool execution sandboxing requires process-level isolation, not network isolation

**What it looks like**:
```
┌──────────────────────────────────────────┐
│           Harness Core (in-process)       │
│  ┌────────┐    ┌───────────────────────┐  │
│  │ Agent  │───▶│    Tool System (H2)   │  │
│  │  (H3)  │    │  ┌─────────────────┐  │  │
│  └────────┘    │  │  MCP Client      │──┼──┼──▶ External MCP Server A
│                │  │  (discovers       │  │  │   (file system tools)
│                │  │   tools from      │──┼──┼──▶ External MCP Server B
│                │  │   MCP servers)    │  │  │   (database tools)
│                │  └─────────────────┘  │  │
│                │  ┌─────────────────┐  │  │
│                │  │  Sandbox         │  │  │
│                │  │  (local exec)    │  │  │
│                │  └─────────────────┘  │  │
│                └───────────────────────┘  │
└──────────────────────────────────────────┘
```

**Verdict**: H2 is the MCP integration point, not an MCP server itself.

---

### H3 — Agent Framework: ❌ NOT an MCP server

**What it is**: A ReAct reasoning loop (Reason → Act → Observe → Reflect), a planning engine, and agent state machine. This is the brain.

**MCP fit**: None. The agent loop is a tight while-loop that alternates between calling the model (via H1) and calling tools (via H2). Breaking this into an MCP server would require the agent's internal state transitions to cross a network boundary — that's fundamentally wrong. Agent state changes are method calls, not service calls.

**What it would look like (anti-pattern)**:
```
┌─────────┐  MCP call   ┌─────────┐  MCP call   ┌─────────┐
│ H3 Agent│────────────▶│ H2 Tools│────────────▶│ H1 Mesh │
│ Server  │◀────────────│ Server  │◀────────────│ Server  │
└─────────┘             └─────────┘             └─────────┘
     │ MCP call                                    │ HTTP
     ▼                                             ▼
┌─────────┐                                  ┌───────────┐
│ H4 Mem  │                                  │ External  │
│ Server  │                                  │ AI APIs   │
└─────────┘                                  └───────────┘
```

Each agent step = 4 serialized network calls minimum. Real agents take 5–15 steps. That's 20–60 network round-trips per task. **P50 latency would go from ~2s to ~15s+**.

**Verdict**: Must be in-process. This is the most latency-sensitive component.

---

### H4 — Memory Systems: ⚠️ Borderline — lean NO

**What it is**: Three-tier memory (STM ring buffer, MTM SQLite + embeddings, LTM vector DB + summarization) with read/write/forget operations.

**MCP argument for**: Memory could be a "resource" in MCP terms. You could expose `memory_read` and `memory_write` as MCP tools.

**MCP argument against**: 
- STM is a ring buffer that the agent reads/writes on every single reasoning step. Network overhead here would be punishing.
- MTM retrieval is part of the agent's "observe" phase — it happens synchronously during reasoning.
- The embedding provider (sentence-transformers or remote API) is already a network call. Adding another hop for the memory store itself compounds latency.
- Memory is shared state between agents, workflows, and the scheduler — having it in-process avoids distributed state synchronization problems.

**Verdict**: Keep in-process. If LTM grows to need horizontal scaling later, extract it as a dedicated service with a local caching layer — but not via MCP, via a fast binary protocol (gRPC).

---

### H5 — Workflow Scheduler: ❌ NOT an MCP server

**What it is**: A DAG execution engine with cron/event/webhook triggers, human-in-the-loop approval gates, and state persistence (pause/resume).

**MCP fit**: None. MCP has no concept of workflows, DAGs, scheduling, or state machines. This is an orchestration engine, not a tool server.

**What would make sense**: The Scheduler could **trigger MCP tool calls** as workflow steps. For example, a workflow step could be "call the file-system MCP server to read a file, then pass the result to an agent." But that's the Scheduler acting as an MCP *client*, not being an MCP server.

**Verdict**: Must be in-process with the agent and tools it orchestrates.

---

### H6 — Skills Library: ✅ EXCELLENT MCP fit

**What it is**: A composable, versioned catalog of reusable mid-level capabilities: code review, data analysis, summarization, translation, debugging, file organization. Skills are **tool-shaped** — they have named inputs, produce outputs, and are discovered by agents.

**Why MCP fits perfectly**:
- Skills ARE tools in the MCP sense: named, parameterized, callable
- Skills benefit from independent deployment (e.g., the "code review" skill could run on a GPU machine)
- Skill versioning maps naturally to MCP server versioning
- Skill isolation (no cross-talk) is enforced by process boundaries
- MCP's tool discovery (`list_tools`) maps directly to skill discovery

**What it looks like**:
```
┌─────────────────────────────────────────────────────┐
│                 Harness Core                         │
│  ┌──────────────────────────────────────────────┐   │
│  │         Skill Registry (H6 client)           │   │
│  │  Discovers skills from MCP servers           │   │
│  │  Caches skill schemas locally                │   │
│  └──────────────┬───────────────────────────────┘   │
└─────────────────┼───────────────────────────────────┘
                  │ MCP (stdio or SSE)
     ┌────────────┼────────────┬──────────────────┐
     ▼            ▼            ▼                  ▼
┌─────────┐ ┌─────────┐ ┌──────────┐     ┌──────────────┐
│ MCP     │ │ MCP     │ │ MCP      │     │ MCP          │
│ Server  │ │ Server  │ │ Server   │ ... │ Server       │
│ code    │ │ data    │ │ summar-  │     │ translator   │
│ review  │ │ analysis│ │ izer     │     │              │
└─────────┘ └─────────┘ └──────────┘     └──────────────┘
```

Each skill server can be developed, deployed, scaled, and versioned independently. The harness discovers them via MCP and presents them to agents as available capabilities.

**Verdict**: **YES — this is where MCP shines.** Build each skill category as its own MCP server.

---

### H7 — Domain Adaptation: ✅ GOOD MCP fit (as resources)

**What it is**: RAG-based knowledge retrieval, domain detection, domain-specific prompt libraries, knowledge indexing.

**Why MCP fits**:
- Domain knowledge documents are classic MCP **resources** (`resources/list`, `resources/read`)
- Domain detection can be exposed as an MCP **tool** (`detect_domain(query: str) → domain_id: str`)
- Domain prompt libraries map to MCP **prompts** (`prompts/list`, `prompts/get`)
- Each domain kit (CodeKit, LegalKit, MedicalKit, FinanceKit) is a natural MCP server boundary
- RAG indexing is compute-intensive and benefits from isolated deployment

**What it looks like**:
```
┌─────────────────────────────────────────────────────┐
│                 Harness Core                         │
│  ┌──────────────────────────────────────────────┐   │
│  │       Domain Manager (H7 client)             │   │
│  │  Auto-detects domain                         │   │
│  │  Retrieves relevant docs from MCP resources  │   │
│  │  Loads domain prompts from MCP prompts       │   │
│  └──────────────┬───────────────────────────────┘   │
└─────────────────┼───────────────────────────────────┘
                  │ MCP (SSE for large docs)
     ┌────────────┼────────────┬──────────────────┐
     ▼            ▼            ▼                  ▼
┌─────────┐ ┌─────────┐ ┌──────────┐     ┌──────────────┐
│ MCP     │ │ MCP     │ │ MCP      │     │ MCP          │
│ Server  │ │ Server  │ │ Server   │ ... │ Server       │
│ CodeKit │ │LegalKit │ │FinanceKit│     │ MedicalKit   │
│ docs +  │ │ docs +  │ │ docs +   │     │ docs +       │
│ prompts │ │ prompts │ │ prompts  │     │ prompts      │
└─────────┘ └─────────┘ └──────────┘     └──────────────┘
```

**Verdict**: **YES — each domain kit as an MCP server exposing resources, tools, and prompts.** This is plug-and-play at its best: add a new domain by deploying a new MCP server.

---

### H8 — User Personalization: ⚠️ Borderline — lean NO

**What it is**: User profiles, preference learning, personal memory, custom skills.

**MCP argument for**: User profiles could be exposed as MCP resources.

**MCP argument against**:
- User profiles are configuration, not tools
- Profile reads happen on every request — network overhead for config reads is unnecessary
- Personalization is tightly coupled with the agent's system prompt construction (which is in-process)
- Custom user skills would already be covered by H6 MCP servers

**Verdict**: Keep in-process. User profiles are a local database read, not a service call.

---

## 5. The Dependency Web: Why Separation Breaks Everything

### The Dependency Graph

```
H0 (Foundation)
 │
 ├──▶ H1 (Provider Mesh) ──────────────────────────────────────┐
 │                                                              │
 ├──▶ H2 (Tool System) ───────────────────────────────────┐    │
 │         │                                               │    │
 │         └──▶ H3 (Agent Framework) ──────────────┐       │    │
 │                  │         │                     │       │    │
 │                  │         └──▶ H4 (Memory)      │       │    │
 │                  │               │                │       │    │
 │                  │               └──▶ H5 (Workflow│Sched) │   │
 │                  │                        │        │       │    │
 │                  │                        │        │       │    │
 │                  │    ┌───────────────────┘        │       │    │
 │                  │    │                            │       │    │
 │                  ▼    ▼                            ▼       ▼    │
 │              H6 (Skills) ◀──────── H4 ────────▶ H7 (Domain)  │
 │                  │         │                                     │
 │                  └─────────┼─────────────────────────────────────┘
 │                            ▼
 └──────────────────────▶ H8 (User Personalization)
```

### What Happens If You Split Into MCP Servers

Let's trace a single agent task through nine separate MCP servers:

```
User Query: "Review this Python code for security issues and suggest fixes"

1. Base App → H8 (MCP): "Load user profile"         [network call]
2. Base App → H7 (MCP): "Detect domain"              [network call]
3. Base App → H7 (MCP): "Get CodeKit prompts"        [network call]
4. Base App → H6 (MCP): "Discover skills"            [network call]
5. Base App → H3 (MCP): "Create agent"               [network call]
6. H3 → H4 (MCP): "Get memory"                      [network call]
7. H3 → H1 (MCP): "Call model"                      [network call]
   H1 → External API: "Call Kimi/DeepSeek"           [network call]
8. Model responds: "I need to run code_review tool"
9. H3 → H2 (MCP): "Execute code_review tool"         [network call]
   H2 → H6 (MCP): "Run code_review skill"            [network call]
10. H2 → H3 (MCP): "Inject result"                   [network call]
11. H3 → H1 (MCP): "Call model with results"          [network call]
    H1 → External API: "Call Kimi/DeepSeek"           [network call]
12. Model responds: final answer
13. H3 → H4 (MCP): "Save memory"                     [network call]
14. H3 → Base App (MCP): "Return result"              [network call]

Total: ~14 internal network calls + 2 external API calls
Latency per internal MCP call: ~5-10ms (local stdio) or ~20-50ms (remote SSE)
Total internal overhead: 70-700ms of pure serialization/transport
```

Now compare with the in-process version:
```
User Query → Agent → Tools → Model API (2 external calls)
Internal calls: 0 network hops, all function calls (~microseconds)
```

**The distributed version adds 70-700ms of overhead to every single agent task.** For a system handling thousands of queries per hour, this is fatal.

### Shared State Problem

Phases 3, 4, and 5 all operate on the same **conversation context, agent state, and workflow state**. Splitting them forces you to either:

- **Pass state by value** (serialize entire agent state in every MCP call — enormous overhead)
- **Share state via a database** (introduces a new distributed state problem with locking and consistency)
- **Use sticky sessions** (defeats the purpose of independent services)

None of these are good options.

---

## 6. Recommended Architecture: Single-Core + MCP Satellites

### The Architecture Diagram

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
│  │  (Router +    │  │  (ReAct +    │  │                           │  │
│  │   Fallback +  │  │   Planning + │  │                           │  │
│  │   Cost Track) │  │   State)     │  │                           │  │
│  └──────┬───────┘  └──────┬───────┘  └─────────────┬─────────────┘  │
│         │                 │                        │                │
│         │    ┌────────────┼────────────────────────┘                │
│         │    │            │                                         │
│         ▼    ▼            ▼                                         │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │              SHARED CORE SERVICES (in-process)                │   │
│  │  ┌──────────────┐  ┌──────────────┐  ┌────────────────────┐  │   │
│  │  │ H2: Tool     │  │ H4: Memory   │  │ H8: User Profiles  │  │   │
│  │  │ System       │  │ Systems      │  │ (config, prefs,    │  │   │
│  │  │ (Registry +  │  │ (STM + MTM + │  │  personal memory)  │  │   │
│  │  │  Sandbox +   │  │  LTM Core)   │  │                    │  │   │
│  │  │  MCP Client) │  │              │  │                    │  │   │
│  │  └──────┬───────┘  └──────────────┘  └────────────────────┘  │   │
│  └─────────┼────────────────────────────────────────────────────┘   │
└────────────┼────────────────────────────────────────────────────────┘
             │
             │  MCP Protocol (stdio for local, SSE for remote)
             │
     ┌───────┼───────────────┬──────────────────┬────────────────┐
     │       │               │                  │                │
     ▼       ▼               ▼                  ▼                ▼
┌─────────┐ ┌──────────┐ ┌──────────┐    ┌──────────┐    ┌──────────┐
│ MCP     │ │ MCP      │ │ MCP      │    │ MCP      │    │ MCP      │
│ Server  │ │ Server   │ │ Server   │    │ Server   │    │ Server   │
│ H6:     │ │ H6:      │ │ H7:      │    │ H7:      │    │ H7:      │
│ code_   │ │ data_    │ │ CodeKit  │    │LegalKit  │    │FinanceKit│
│ review  │ │ analysis │ │ (RAG)    │    │ (RAG)    │    │ (RAG)    │
└─────────┘ └──────────┘ └──────────┘    └──────────┘    └──────────┘
    ▲            ▲              ▲               ▲               ▲
    │            │              │               │               │
    └────────────┴──────────────┴───────────────┴───────────────┘
         Deploy independently. Discover via MCP at runtime.
         Add new skills/domains WITHOUT restarting the core.
```

### Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| **H0-H5 + H8 in single process** | Tight coupling, shared state, latency requirements |
| **H6 as MCP servers** | Skills are tool-shaped; benefit from isolation and independent deployment |
| **H7 as MCP servers** | Domain kits are resource-shaped; RAG is compute-heavy; independent onboarding |
| **H2 as MCP client, not server** | Tool System connects to MCP servers, not the other way around |
| **DI-based modularity within monolith** | Clean separation without network overhead |
| **MCP for skills/domains only** | These are the "plug-and-play" surfaces; everything else is core infrastructure |

---

## 7. What "Plug-and-Play" Actually Means Here

The user's goal — "a very flexible base app that could use the different harness features in a plug and play architecture" — is absolutely valid. But MCP servers are the wrong mechanism for most of it. Here's what plug-and-play looks like in the recommended architecture:

### Within the Core (DI-Based Plug-and-Play)

```python
# The base app composes harness features via dependency injection,
# not via network calls.

class ModelHarness:
    """Plug-and-play via constructor injection."""
    
    def __init__(
        self,
        provider_mesh: ProviderMesh,        # H1 (required)
        tool_system: ToolSystem,            # H2 (required)
        agent_framework: AgentFramework,    # H3 (optional — can use raw queries)
        memory_systems: MemorySystems,      # H4 (optional — stateless mode)
        workflow_scheduler: WorkflowScheduler,  # H5 (optional)
        user_profiles: UserProfiles,        # H8 (optional)
        mcp_skill_servers: list[MCPConnection],    # H6 via MCP
        mcp_domain_servers: list[MCPConnection],   # H7 via MCP
    ):
        ...

# Minimal deployment: just routing + tools
minimal_harness = ModelHarness(
    provider_mesh=KimiMesh(),
    tool_system=BasicToolSystem(),
)

# Full deployment: everything
full_harness = ModelHarness(
    provider_mesh=SmartMesh(),
    tool_system=SandboxedToolSystem(mcp_connections=[...]),
    agent_framework=ReActFramework(),
    memory_systems=TieredMemory(stm=True, mtm=True, ltm=True),
    workflow_scheduler=DAGScheduler(),
    user_profiles=SQLProfileStore(),
    mcp_skill_servers=[code_review_conn, data_analysis_conn],
    mcp_domain_servers=[codekit_conn, legalkit_conn],
)
```

### Via MCP (True Remote Plug-and-Play)

```python
# Adding a new skill: deploy the MCP server, register its connection.
# No core restart needed.

harness.register_mcp_server(
    MCPConnection(
        name="security_auditor",
        transport="stdio",
        command="python -m skills.security_auditor",
    )
)

# Adding a new domain: same pattern.
harness.register_mcp_server(
    MCPConnection(
        name="medical_kit",
        transport="sse",
        url="https://medical-rag.internal/mcp",
    )
)
```

### The Plug-and-Play Matrix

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

Build H0-H5 as a single Python package with clean internal boundaries:

```
model_harness/
├── core/
│   ├── __init__.py
│   ├── harness.py          # ModelHarness (composer)
│   └── config.py            # Configuration models
├── provider_mesh/           # H1
│   ├── router.py
│   ├── strategies.py        # LeastCost, LeastLatency, RoundRobin, etc.
│   ├── adapters/            # KimiAdapter, GLMAdapter, DeepSeekAdapter
│   └── cost_tracker.py
├── tool_system/             # H2
│   ├── registry.py
│   ├── schema_generator.py
│   ├── executor.py
│   ├── sandbox.py
│   └── mcp_client.py        # ← Connects to H6/H7 MCP servers
├── agent_framework/         # H3
│   ├── base_agent.py
│   ├── react_loop.py
│   ├── planning_engine.py
│   └── state_manager.py
├── memory_systems/          # H4
│   ├── stm.py               # Ring buffer
│   ├── mtm.py               # SQLite + embeddings
│   ├── ltm.py               # Vector DB
│   └── embedding_provider.py
├── workflow_scheduler/      # H5
│   ├── dag_runner.py
│   ├── step_types.py
│   ├── triggers.py          # Cron, event, webhook
│   └── state_persistence.py
└── user_profiles/           # H8
    ├── profile_store.py
    └── preference_learner.py
```

**Key rule**: Each module communicates with others via defined interfaces (Protocol classes), not direct imports. This gives you 90% of the "plug and play" benefit with 0% of the network overhead.

### Phase 2: MCP Skill Servers (Sprints 7–10)

Build H6 skill packages as independent MCP servers:

```
mcp_skills/
├── code_review/
│   ├── server.py            # MCP server (stdio)
│   ├── tools.py             # Tool definitions
│   └── prompts.py           # Review prompt templates
├── data_analysis/
│   ├── server.py
│   ├── tools.py
│   └── requirements.txt     # pandas, numpy, matplotlib
├── summarizer/
│   ├── server.py
│   └── tools.py
├── translator/
│   ├── server.py
│   └── tools.py
├── debugger/
│   ├── server.py
│   └── tools.py
└── file_organizer/
    ├── server.py
    └── tools.py
```

Each server is a standalone Python package that can be:
- Run locally via `stdio` (for development)
- Deployed as a container with SSE transport (for production)
- Versioned independently
- Scaled horizontally if needed

### Phase 3: MCP Domain Servers (Sprints 11–14)

Build H7 domain kits as MCP servers exposing resources + prompts:

```
mcp_domains/
├── codekit/
│   ├── server.py            # MCP server (SSE for large docs)
│   ├── resources.py         # Document indexer + retriever
│   ├── prompts.py           # Domain-specific system prompts
│   └── knowledge/           # Indexed documentation
├── legalkit/
│   ├── server.py
│   ├── resources.py
│   └── knowledge/
├── financekit/
│   ├── server.py
│   ├── resources.py
│   └── knowledge/
└── medicalkit/
    ├── server.py
    ├── resources.py
    └── knowledge/
```

---

## 9. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| **Monolith becomes a "big ball of mud"** | Medium | High | Strict Protocol-based interfaces; integration tests per boundary; architectural fitness functions in CI |
| **MCP servers add latency to tool calls** | Medium | Medium | Cache tool schemas locally; use stdio for local servers (sub-ms overhead); batch tool discovery |
| **MCP protocol changes break integrations** | Low | Medium | Pin MCP version; integration tests against MCP SDK; abstract behind MCPClient adapter |
| **Skill servers need core state** | Medium | Medium | Design skills to be stateless; pass all needed context in tool parameters; use LTM for persistence |
| **Debugging across MCP boundaries** | High | Medium | Structured logging with correlation IDs; OpenTelemetry tracing across MCP calls; MCP call audit log |
| **Skill server goes down** | Medium | High | Health checks; automatic fallback to "skill unavailable" message; circuit breaker pattern |

---

## 10. Final Verdict

### The Nine-Server MCP Architecture: ❌ REJECTED

Building each harness phase (0–8) as a separate MCP server would:

- Add **70–700ms of serialization/transport overhead** to every agent task
- Create a **distributed state management nightmare** across phases that share conversation context
- Force **14+ network calls** for what should be 14 function calls
- Make debugging **exponentially harder** (distributed tracing required for every agent step)
- Violate MCP's design intent (MCP is for exposing tools/resources to models, not for internal system architecture)
- Break the **tight agent reasoning loop** that needs sub-millisecond state transitions

### The Recommended Architecture: ✅ APPROVED

| Layer | Location | Communication |
|-------|----------|---------------|
| **H0-H5, H8** | Monolithic Core | In-process function calls via Protocol interfaces |
| **H6 (Skills)** | MCP Servers (one per skill category) | MCP stdio/SSE |
| **H7 (Domains)** | MCP Servers (one per domain kit) | MCP SSE (resources + prompts) |
| **H2 (Tool System)** | Core (acts as MCP client) | Connects to H6/H7 MCP servers |

This gives you:

- **Zero network overhead** for the 90% of calls that are core-internal
- **True plug-and-play** for skills and domain kits (deploy a new MCP server, discover at runtime)
- **Independent deployment** for the components that actually benefit from it
- **Clean failure boundaries**: a crashed skill server doesn't take down the agent
- **Alignment with MCP's purpose**: skills and domain knowledge are exactly what MCP was designed for

### The "Plug and Play" Promise, Delivered

```python
# This is the vision. This is achievable.

# Start with a minimal harness
harness = ModelHarness(provider_mesh=KimiMesh(), tool_system=BasicToolSystem())

# Plug in agent capability later
harness.use(ReActFramework())

# Plug in memory later
harness.use(TieredMemory(stm=True, mtm=True, ltm=False))

# Plug in workflows later
harness.use(DAGScheduler())

# Plug in skills via MCP — deploy once, available everywhere
harness.connect_mcp(MCPConnection("code_review", transport="stdio", 
                    command="python -m skills.code_review"))

# Plug in domain knowledge via MCP — index once, use forever
harness.connect_mcp(MCPConnection("codekit", transport="sse",
                    url="https://codekit.internal/mcp"))

# All without restarting, without touching core code,
# and without paying a latency tax on internal operations.
```

**The instinct was right — plug-and-play is the goal. MCP is the right tool for the outer ring (skills, domains). But the inner core (routing, agents, memory, workflows) needs to stay in-process. The architecture is not "9 MCP servers" — it's "1 monolith + N skill/domain MCP servers."**

---

> **Next Step**: If this recommendation is approved, I'll create a detailed sprint plan for Phase 1 (Core Monolith) with specific task breakdowns, interface contracts, and test strategies for each internal module boundary.
