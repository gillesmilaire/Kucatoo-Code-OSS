# Model Harness (aap)

**Unified AI Orchestration Layer — Plug-and-Play Model Middleware**

> **Version**: 1.0.0  
> **Architecture**: Monolithic Core (H0-H5, H8) + MCP Satellites (H6, H7)  
> **License**: Proprietary

---

## Table of Contents

1. [What Is Model Harness?](#1-what-is-model-harness)
2. [Architecture Overview](#2-architecture-overview)
3. [Prerequisites](#3-prerequisites)
4. [Installation](#4-installation)
5. [Configuration](#5-configuration)
6. [Quick Start](#6-quick-start)
7. [Usage Guide](#7-usage-guide)
8. [MCP Integration](#8-mcp-integration)
9. [Development & Testing](#9-development--testing)
10. [Maintenance](#10-maintenance)
11. [Project Structure](#11-project-structure)
12. [Troubleshooting](#12-troubleshooting)

---

## 1. What Is Model Harness?

**Model Harness** is a middleware layer that sits between your application and AI model providers (Kimi, DeepSeek, GLM, and any OpenAI-compatible API). Instead of raw point-to-point prompts, it provides:

| Capability | Phase | Description |
|------------|-------|-------------|
| **Provider Mesh** | H1 | Multi-provider routing, fallback, load balancing, cost tracking |
| **Tool System** | H2 | Register Python functions as AI-callable tools with sandboxed execution |
| **Agent Framework** | H3 | ReAct reasoning loop with planning, self-correction, and multi-step tool use |
| **Memory Systems** | H4 | Three-tier memory: short-term (conversation), medium-term (session KV), long-term (vector semantic) |
| **Workflow Scheduler** | H5 | DAG-based workflow engine with cron/event scheduling and branching |
| **Skills Library** | H6 | MCP satellite servers for composable, versioned skill packages |
| **Domain Adaptation** | H7 | MCP resource servers for domain-specific knowledge (legal, medical, finance) |
| **User Personalization** | H8 | User profiles, preference learning, interaction history |

### Design Philosophy

- **Plug-and-Play**: Every module is swappable via Protocol-based dependency injection. Swap the provider mesh, tool system, agent framework, or memory backend independently.
- **No Network Overhead**: Core modules (H0-H5, H8) run in-process. Only Skills (H6) and Domains (H7) use MCP over stdio/HTTP.
- **OpenAI-Compatible**: All providers speak the OpenAI SDK wire protocol — one interface, many backends.

---

## 2. Architecture Overview

```
                    ┌──────────────────────────┐
                    │   User / Client Layer     │
                    │  (Python SDK / REST / CLI)│
                    └─────────────┬────────────┘
                                  │
                    ┌─────────────▼────────────┐
                    │     ModelHarness Core    │
                    │                          │
                    │  ┌──────────┐ ┌────────┐ │
                    │  │Provider  │ │ Tool   │ │
                    │  │Mesh (H1) │ │System  │ │
                    │  └──────────┘ │(H2)    │ │
                    │               └────────┘ │
                    │  ┌──────────┐ ┌────────┐ │
                    │  │Agent     │ │Memory  │ │
                    │  │Framework │ │Systems │ │
                    │  │(H3)      │ │(H4)    │ │
                    │  └──────────┘ └────────┘ │
                    │  ┌──────────┐ ┌────────┐ │
                    │  │Workflow  │ │User    │ │
                    │  │Scheduler │ │Profiles│ │
                    │  │(H5)      │ │(H8)    │ │
                    │  └──────────┘ └────────┘ │
                    └─────────────┬────────────┘
                                  │
              ┌───────────────────┼───────────────────┐
              │                   │                   │
    ┌─────────▼──────┐  ┌────────▼───────┐  ┌────────▼──────┐
    │ MCP Skills (H6)│  │MCP Domains(H7)│  │ Provider APIs │
    │ code_review    │  │ legal, medical │  │ Kimi,DeepSeek │
    │ (stdio/SSE)    │  │ finance        │  │ GLM, OpenAI   │
    └────────────────┘  └────────────────┘  └───────────────┘
```

The core modules run **in-process** with direct function calls. Skills and domains run as **MCP satellite servers** communicating via stdio or SSE. This avoids the latency nightmare of a fully distributed system while keeping cross-cutting capabilities independently deployable.

---

## 3. Prerequisites

| Requirement | Minimum Version | Notes |
|-------------|----------------|-------|
| **Python** | 3.11+ | 3.12 recommended |
| **pip** | 23.0+ | Comes with Python |
| **virtualenv/venv** | Built-in | For isolated environment |

### API Keys (at least one required)

| Provider | Environment Variable | Sign-Up URL |
|----------|---------------------|-------------|
| Kimi | `KIMI_API_KEY` | https://platform.kimi.ai/docs/overview |
| DeepSeek | `DEEPSEEK_API_KEY` | https://platform.deepseek.com |
| GLM | `GLM_API_KEY` | https://z.ai/model-api |

### Optional Dependencies

- **ChromaDB** (H4 LTM): Installed automatically via `requirements.txt`
- **sentence-transformers** (H4 embeddings): Installed automatically for local embeddings
- **MCP SDK** (H6/H7): Install separately with `pip install mcp>=1.0.0` if using MCP servers

### OS Support

| Platform | Status |
|----------|--------|
| Windows 10/11 | ✅ Fully supported (`start.bat`, `create_venv.bat`) |
| macOS 12+ | ✅ Supported (`start.sh`) |
| Linux (Ubuntu 20.04+) | ✅ Supported (`start.sh`) |

---

## 4. Installation

### Step-by-Step (Windows)

```batch
# 1. Clone or navigate to the project directory
cd "Plans v1_V1.01"

# 2. Create virtual environment and install dependencies
create_venv.bat

# Or manually:
python -m venv venv
venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Step-by-Step (macOS / Linux)

```bash
# 1. Navigate to project directory
cd "Plans v1_V1.01"

# 2. Create virtual environment
python3 -m venv venv

# 3. Activate and install
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Verifying Installation

```bash
# With venv activated
python -c "from model_harness import ModelHarness; print('✓ Model Harness v' + __import__('model_harness').__version__)"
```

Expected output: `✓ Model Harness v1.0.0`

---

## 5. Configuration

### Environment Variables

Create a `.env` file in the project root:

```bash
# Required: at least one API key
KIMI_API_KEY=sk-your-kimi-api-key-here
DEEPSEEK_API_KEY=sk-your-deepseek-api-key-here
GLM_API_KEY=your-glm-api-key-here

# Optional: application settings
PORT=5050                      # Default: 5050
LOG_LEVEL=INFO                 # DEBUG | INFO | WARNING | ERROR
DATA_DIR=data                  # Where databases and state are stored
```

### YAML Configuration (Advanced)

For production deployments, create a `config.yaml`:

```yaml
# config.yaml
harness_name: "Production Harness"
debug: false
log_level: "INFO"

providers:
  - model_id: "kimi-k2.7-code"
    provider: "kimi"
    api_base: "https://api.moonshot.ai/v1"
    api_key_env: "KIMI_API_KEY"
    priority: 1

default_model: "kimi-k2.7-code"
default_routing_strategy: "least_cost"

memory:
  stm_enabled: true
  mtm_enabled: true
  ltm_enabled: true
  ltm_vector_store: "chromadb"
  ltm_embedding_model: "all-MiniLM-L6-v2"

agent:
  default_strategy: "react"
  max_steps: 15
  enable_planning: true
  enable_self_correction: true

workflow:
  state_backend: "file"
  state_dir: "data/workflows"
```

Load it in code:

```python
from model_harness.core.config import HarnessConfig

config = HarnessConfig.from_yaml("config.yaml")
```

### Pre-Configured Provider Presets

The following presets are available in `model_harness.core.config`:

| Preset | Model ID | Provider | Best For |
|--------|----------|----------|----------|
| `KIMI_K27_CODE` | `kimi-k2.7-code` | Kimi | Code generation, complex reasoning |
| `KIMI_K27_HIGHSPEED` | `kimi-k2.7-highspeed` | Kimi | Fast, cost-effective responses |
| `DEEPSEEK_V4_PRO` | `deepseek-v4-pro` | DeepSeek | Professional-grade reasoning |
| `DEEPSEEK_V4_FLASH` | `deepseek-v4-flash` | DeepSeek | Quick, cheap inference |
| `GLM_52_CODE` | `glm-5.2-code` | GLM | Chinese language, code tasks |

---

## 6. Quick Start

### Start the Application

**Windows:**
```batch
start.bat
```

**macOS / Linux:**
```bash
chmod +x start.sh
./start.sh
```

### Your First Query (Python SDK)

```python
import asyncio
from model_harness.factory import create_minimal_harness
from model_harness.core.config import KIMI_K27_HIGHSPEED

async def main():
    # Quick-start: minimal harness with one model
    harness = create_minimal_harness(models=[KIMI_K27_HIGHSPEED])

    # Simple query
    response = await harness.query("Explain quantum computing in one paragraph.")
    print(f"Model: {response.model_used}")
    print(f"Response: {response.message.content}")
    print(f"Cost: ${response.cost_usd:.6f}")

    await harness.shutdown()

asyncio.run(main())
```

### With an Agent and Tools

```python
import asyncio
from model_harness.factory import create_agent_harness
from model_harness.core.config import KIMI_K27_CODE

async def main():
    harness = create_agent_harness(models=[KIMI_K27_CODE])

    # Register custom tools
    @harness.tool_system.register_tool(tags=["math"])
    def multiply(a: float, b: float) -> float:
        """Multiply two numbers together."""
        return a * b

    @harness.tool_system.register_tool(tags=["math"])
    def add(a: float, b: float) -> float:
        """Add two numbers together."""
        return a + b

    # Agent query — the model will reason and call tools as needed
    result = await harness.query(
        "If a store sells 7 apples at $3 each and 4 oranges at $5 each, "
        "what is the total cost? Use the tools to calculate.",
        use_agent=True,
        tools=["math"],
    )

    print(f"Answer: {result.message.content}")
    print(f"Agent steps: {result.tool_calls_made}")

    await harness.shutdown()

asyncio.run(main())
```

### Run the Full Demo Suite

```bash
# With venv activated
python examples/full_demo.py
```

This runs 8 demos covering: plug-and-play composition, tool registration, agent reasoning, workflow DAGs, three-tier memory, user profiles, MCP connections, and direct queries.

---

## 7. Usage Guide

### 7.1 Harness Creation Patterns

#### Minimal (direct model calls)
```python
from model_harness.factory import create_minimal_harness

harness = create_minimal_harness()  # Uses DEFAULT_PROVIDERS
response = await harness.query("Hello!")
```

#### Agent-Capable (multi-step reasoning with tools)
```python
from model_harness.factory import create_agent_harness

harness = create_agent_harness(use_memory=True)
result = await harness.query(
    "Analyze this code for bugs",
    use_agent=True,
    tools=["code_review", "file"],
)
```

#### Full Production (all modules)
```python
from model_harness.factory import create_full_harness

harness = create_full_harness(
    use_workflows=True,
    use_user_profiles=True,
)
```

#### Manual Composition (full control)
```python
from model_harness import ModelHarness
from model_harness.provider_mesh import ProviderMesh
from model_harness.tool_system import ToolSystem
from model_harness.agent_framework import ReActFramework
from model_harness.memory_systems import TieredMemory

mesh = ProviderMesh(models=[...])
tools = ToolSystem()
agent = ReActFramework(provider_mesh=mesh, tool_system=tools)
memory = TieredMemory(stm_enabled=True, mtm_enabled=True, ltm_enabled=True)

harness = ModelHarness(
    provider_mesh=mesh,
    tool_system=tools,
    agent_framework=agent,
    memory_systems=memory,
)
```

### 7.2 Query Methods

```python
# Direct model call (no agent)
response = await harness.query(
    "Summarize this article...",
    model_id="kimi-k2.7-code",     # Optional: override model
    temperature=0.3,
    max_tokens=2048,
    session_id="user_123_session",  # Enables memory
    user_id="user_123",             # Enables personalization
)

# Agent-powered query (multi-step with tools)
result = await harness.query(
    "Research and compare three Python web frameworks",
    use_agent=True,                 # Route through agent framework
    tools=["web_search", "code_exec"],
    agent_max_steps=10,
)

# Streaming response (real-time token output)
async for chunk in harness.query_stream("Write a poem about AI"):
    print(chunk, end="", flush=True)
```

### 7.3 Module Management

```python
# Plug modules in/out at runtime
from model_harness.memory_systems import TieredMemory

harness.use(TieredMemory())       # Add memory
harness.remove("agent_framework") # Remove agent
harness.use(agent)                # Re-add agent

# Inspect capabilities
print(harness.capabilities)
# {'provider_mesh': 'ProviderMesh', 'tool_system': 'ToolSystem',
#  'agent_framework': 'ReActFramework', 'memory_systems': 'TieredMemory',
#  'workflow_scheduler': None, 'user_profiles': None, 'initialized': True}
```

### 7.4 Tool Registration

```python
from model_harness.tool_system import ToolSystem

tools = ToolSystem(sandbox_enabled=True)

# Simple tool
@tools.register_tool(tags=["utility"])
def get_current_time() -> str:
    """Return the current server timestamp."""
    from datetime import datetime
    return datetime.now().isoformat()

# Tool requiring confirmation for safety
@tools.register_tool(tags=["file"], requires_confirmation=True)
def write_file(path: str, content: str) -> str:
    """Write content to a file. REQUIRES CONFIRMATION."""
    with open(path, "w") as f:
        f.write(content)
    return f"Written {len(content)} bytes to {path}"

# Tool with type hints auto-generating JSON Schema
@tools.register_tool(tags=["database"], timeout_sec=15.0)
def query_database(sql: str, limit: int = 100) -> list[dict]:
    """Execute a read-only SQL query against the database."""
    # Implementation here
    ...

# List all registered tools
for tool in tools.list_tools():
    print(f"{tool['name']} — {tool['description']}")

# Get tools in OpenAI function-calling format
openai_tools = tools.get_openai_tools(tags=["utility"])
```

### 7.5 Workflow Definition

```python
from model_harness.core.interfaces import (
    WorkflowDefinition, WorkflowStep, StepType,
)

workflow = WorkflowDefinition(
    id="daily_report",
    name="Daily Report Generator",
    description="Fetch data, analyze, and save the report",
    steps=[
        WorkflowStep(
            id="fetch",
            type=StepType.TOOL,
            config={"tool": "fetch_data", "args": {"source": "api"}},
        ),
        WorkflowStep(
            id="analyze",
            type=StepType.MODEL,
            config={"prompt": "Analyze this data: {{fetch.result}}"},
            depends_on=["fetch"],
        ),
        WorkflowStep(
            id="save",
            type=StepType.TOOL,
            config={"tool": "save_result", "args": {"data": "{{analyze.result}}", "dest": "db"}},
            depends_on=["analyze"],
        ),
    ],
)
```

### 7.6 Memory Systems

```python
from model_harness.memory_systems import TieredMemory

memory = TieredMemory(
    stm_enabled=True,           # Short-term: conversation buffer
    mtm_enabled=True,           # Medium-term: session key-value
    ltm_enabled=True,           # Long-term: vector semantic search
    ltm_vector_store="chromadb",
    data_dir="data",
)

# STM: conversation messages (automatic via harness.query with session_id)
memory.stm_write("session_1", Message(role=MessageRole.USER, content="Hello"))

# MTM: session-scoped key-value
await memory.mtm_set("session_1", "current_topic", "AI Safety", ttl_sec=3600)
topic = await memory.mtm_get("session_1", "current_topic")

# LTM: semantic storage and retrieval
await memory.ltm_store(
    "Python is known for readability and simplicity.",
    metadata={"topic": "python", "category": "features"},
    importance=0.8,
)
results = await memory.ltm_search("What makes Python easy to learn?", k=5)
for r in results:
    print(f"[{r['score']:.2f}] {r['content']}")
```

### 7.7 User Profiles

```python
from model_harness.user_profiles import UserProfileStore

profiles = UserProfileStore()

# Create profile
await profiles.create_profile(
    user_id="user_abc",
    display_name="Alice",
    preferences={"theme": "dark", "expertise": "senior"},
)

# Record interactions for preference learning
await profiles.record_interaction(
    user_id="user_abc",
    query="Write a Python decorator for timing functions",
    response="Here's how...",
    feedback="positive",
    model_used="kimi-k2.7-code",
)

# Get personalization context (injects into system prompt automatically)
context = await profiles.get_system_prompt_context("user_abc")
```

---

## 8. MCP Integration

Model Harness supports the **Model Context Protocol (MCP)** for skill servers and domain servers. These run as independent processes and communicate via stdio or SSE.

### Connecting an MCP Skill Server

```python
from model_harness.tool_system import ToolSystem
from model_harness.core.interfaces import MCPConnection, MCPTransport

tools = ToolSystem()

# Connect to the built-in code review MCP server
connection = MCPConnection(
    name="code_review",
    transport=MCPTransport.STDIO,
    command="python -m mcp_skills.code_review",
    timeout_sec=30.0,
)

await tools.connect_mcp_server(connection)
# Tools are now available as: code_review.review, code_review.check_style, etc.
```

### Available Built-In MCP Servers

| Server | Module | Command |
|--------|--------|---------|
| Code Review | `mcp_skills.code_review` | `python -m mcp_skills.code_review` |
| Legal Domain | `mcp_domains.legal` | `python -m mcp_domains.legal` |

### Running an MCP Server Standalone

```bash
# Start the code review skill server
python -m mcp_skills.code_review

# Start the legal domain server
python -m mcp_domains.legal
```

### Configuring MCP in HarnessConfig

```yaml
mcp:
  enabled: true
  connection_timeout_sec: 30.0
  tool_cache_ttl_sec: 300.0
  max_reconnect_attempts: 3
  servers:
    - name: "code_review"
      transport: "stdio"
      command: "python -m mcp_skills.code_review"
    - name: "legal"
      transport: "stdio"
      command: "python -m mcp_domains.legal"
```

---

## 9. Development & Testing

### Running Tests

```bash
# Run all tests
pytest

# Run with verbose output
pytest -v

# Run a specific test file
pytest tests/test_harness.py

# Run with coverage
pytest --cov=model_harness --cov-report=html
```

### Code Quality

```bash
# Linting with Ruff
ruff check .

# Auto-fix issues
ruff check --fix .

# Formatting with Black
black .

# Type checking (if mypy installed)
mypy model_harness/
```

### Development Workflow

1. **Activate venv**: `venv\Scripts\activate` (Windows) or `source venv/bin/activate` (Unix)
2. **Make changes**: Edit files in `model_harness/`
3. **Run tests**: `pytest -v`
4. **Run lint**: `ruff check .`
5. **Run demo**: `python examples/full_demo.py`

### Adding a New Provider

```python
from model_harness.core.config import ProviderConfig

my_provider = ProviderConfig(
    model_id="my-model-name",
    provider="openai",                    # Provider identifier
    api_base="https://api.example.com/v1",# OpenAI-compatible endpoint
    api_key_env="MY_API_KEY",             # Env var name for the key
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=128_000,
    supports_tools=True,
    priority=5,
    tags=["custom"],
)
```

### Adding a New Tool

```python
@harness.tool_system.register_tool(
    name="my_tool",
    description="Description of what my tool does",
    tags=["category_name"],
    version="1.0.0",
    timeout_sec=30.0,
    requires_confirmation=False,
)
def my_tool(param1: str, param2: int = 10) -> dict:
    """Tool implementation."""
    return {"result": f"Processed {param1} with {param2}"}
```

---

## 10. Maintenance

### Daily Operations

| Task | Command / Action |
|------|-----------------|
| **Start the app** | `start.bat` (Win) or `./start.sh` (Unix) |
| **Check logs** | Look in `uploads/code/` for terminal logs |
| **Monitor data** | Check `data/` directory for databases and state |
| **Update deps** | `pip install --upgrade -r requirements.txt` |

### Backup and Restore

```bash
# Backups are stored in the backups/ directory
# To create a manual backup:
# Zip the entire project directory excluding venv/, data/, __pycache__/

# Windows (PowerShell):
Compress-Archive -Path * -DestinationPath "backups\manual_backup_$(Get-Date -Format 'yyyy-MM-dd_HH-mm-ss').zip" -Force

# Unix:
tar -czf "backups/manual_backup_$(date +%Y-%m-%d_%H-%M-%S).tar.gz" --exclude='venv' --exclude='__pycache__' --exclude='*.pyc' .
```

### Upgrading Dependencies

```bash
# 1. Activate virtual environment
venv\Scripts\activate  # Windows
source venv/bin/activate  # Unix

# 2. Check for outdated packages
pip list --outdated

# 3. Upgrade specific package
pip install --upgrade openai

# 4. Upgrade all (use with caution)
pip install --upgrade -r requirements.txt

# 5. Run tests to verify nothing broke
pytest -v
```

### Data Directory Maintenance

The `data/` directory contains:
- `data/mtm.db` — Medium-term memory (SQLite)
- `data/users.db` — User profiles (SQLite)
- `data/workflows/` — Workflow state files
- ChromaDB vector store (persisted automatically)

```bash
# Clear all data (⚠️ destructive — deletes all memory and profiles)
# Make sure the app is stopped first
rm -rf data/
# Data will be recreated on next startup

# Archive old data
mv data "data_backup_$(date +%Y%m%d)"
```

### Environment Troubleshooting

```bash
# Verify Python version (must be ≥ 3.11)
python --version

# Verify packages are installed
pip list | grep -E "openai|pydantic|chromadb|apscheduler"

# Rebuild virtual environment from scratch
rm -rf venv/
python -m venv venv
source venv/bin/activate  # or venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
```

### SSL Certificate Management

TLS certificates are located in `certs/`:
- `certs/cert.pem` — Server certificate
- `certs/key.pem` — Private key

To regenerate self-signed certificates:
```bash
openssl req -x509 -newkey rsa:4096 -keyout certs/key.pem -out certs/cert.pem -days 365 -nodes -subj "/CN=localhost"
```

---

## 11. Project Structure

```
.
├── README.md                          # ← This file
├── requirements.txt                   # Python dependencies
├── start.bat / start.sh               # Application launcher scripts
├── create_venv.bat                    # Virtual environment setup (Windows)
├── .env                               # Environment variables (create this)
│
├── model_harness/                     # Core library (MAIN SOURCE)
│   ├── __init__.py                    # Public API: ModelHarness, HarnessConfig, interfaces
│   ├── factory.py                     # Quick-start factory functions
│   ├── core/
│   │   ├── config.py                  # Dataclass configs + provider presets
│   │   ├── harness.py                 # Central orchestrator (ModelHarness class)
│   │   └── interfaces.py             # Protocol definitions & DTOs
│   ├── provider_mesh/                 # H1: Multi-provider routing
│   │   └── __init__.py               # ProviderMesh, RoutingStrategy
│   ├── tool_system/                   # H2: Tool registry + sandbox
│   │   └── __init__.py               # ToolSystem, register_tool
│   ├── agent_framework/              # H3: ReAct agent loop
│   │   └── __init__.py               # ReActFramework, AgentStrategy
│   ├── memory_systems/               # H4: STM/MTM/LTM
│   │   └── __init__.py               # TieredMemory
│   ├── workflow_scheduler/           # H5: DAG workflow engine
│   │   └── __init__.py               # DAGScheduler
│   └── user_profiles/                # H8: User personalization
│       └── __init__.py               # UserProfileStore
│
├── mcp_skills/                        # H6: MCP skill servers
│   ├── __init__.py                    # Connection presets
│   └── code_review.py                 # Code review MCP server
│
├── mcp_domains/                       # H7: MCP domain servers
│   ├── __init__.py                    # Connection presets
│   └── legal.py                       # Legal domain MCP server
│
├── guidance-library/                  # Architecture & design docs
│   ├── Model-API.md                   # Model API reference
│   ├── Model-Harness_0-FOUNDATION.md  # Architecture blueprint
│   ├── Model-Harness_1-PROVIDER-MESH.md
│   ├── Model-Harness_2-TOOL-SYSTEM.md
│   ├── Model-Harness_3-AGENT-FRAMEWORK.md
│   ├── Model-Harness_4-MEMORY-SYSTEMS.md
│   ├── Model-Harness_5-WORKFLOW-SCHEDULER.md
│   ├── Model-Harness_6-SKILLS-LIBRARY.md
│   ├── Model-Harness_7-DOMAIN-ADAPTATION.md
│   ├── Model-Harness_8-USER-PERSONALIZATION.md
│   └── workflow_engine_analysis.md
│
├── examples/
│   └── full_demo.py                   # Complete demo suite (8 demos)
│
├── static/                            # Web assets
│   ├── css/
│   ├── images/
│   │   ├── logo.png
│   │   └── favicon.png
│   └── favicon.ico
│
├── certs/                             # TLS certificates
│   ├── cert.pem
│   └── key.pem
│
├── uploads/code/                      # Application logs
├── backups/                           # Automated backups
├── batch_files/                       # Scripts (mirrored in root)
├── data/                              # Runtime data (created on first run)
│   ├── mtm.db
│   ├── users.db
│   └── workflows/
│
├── MCP-Arc.md                         # Architecture decision record
├── kucatoo-findings.md                # Integration analysis
├── kucatoo-findings-2.md              # Additional analysis
├── _check_refs.py                     # Utility: reference checker
└── _fix_kimi_refs.py                  # Utility: Kimi reference fixer
```

---

## 12. Troubleshooting

### Common Issues

| Symptom | Likely Cause | Solution |
|---------|-------------|----------|
| `ModuleNotFoundError: No module named 'model_harness'` | venv not activated | Run `venv\Scripts\activate` or `source venv/bin/activate` |
| `ImportError: cannot import name 'ModelHarness'` | Wrong Python version | Ensure Python ≥ 3.11 (`python --version`) |
| `ERROR: No API key found` | Missing `.env` file or API key | Create `.env` with `KIMI_API_KEY=sk-...` |
| `Connection refused` to API endpoint | Network/firewall issue | Check internet connection; verify `api_base` in config |
| `ChromaDB: sqlite3.OperationalError` | Corrupted vector store | Delete `data/` directory and restart |
| `KeyError: 'KIMI_API_KEY'` | Env var not set | Export or add to `.env` file |
| `RuntimeError: Agent mode requires a ToolSystem` | Agent used without tools | Plug in a ToolSystem or use `create_agent_harness()` |
| Virtual environment not found | `venv/` not created yet | Run `create_venv.bat` first |

### Debug Mode

Enable debug logging for detailed diagnostics:

```python
import logging
logging.basicConfig(level=logging.DEBUG)

# Or set in config:
from model_harness.core.config import HarnessConfig
config = HarnessConfig(debug=True, log_level="DEBUG")
```

### Health Check

```python
# Verify provider connectivity
mesh = harness.provider_mesh
for model in mesh.get_available_models():
    healthy = await mesh.health_check(model.model_id)
    print(f"{model.model_id}: {'✓ Healthy' if healthy else '✗ Unreachable'}")
```

### Getting Help

1. **Architecture docs**: See `guidance-library/` for detailed phase documentation
2. **Architecture decisions**: See `MCP-Arc.md` for the MCP architecture rationale
3. **Demo code**: See `examples/full_demo.py` for working examples of every feature
4. **Interface contracts**: See `model_harness/core/interfaces.py` for all Protocol definitions

---

## Quick Reference Card

```python
# ─── Import ─────────────────────────────────
from model_harness import ModelHarness, HarnessConfig
from model_harness.factory import (
    create_minimal_harness,    # Just model calls
    create_agent_harness,      # + agent + tools + memory
    create_full_harness,       # + workflows + user profiles
)

# ─── Create ─────────────────────────────────
harness = create_minimal_harness()       # Easiest start
harness = create_agent_harness()          # Agent + memory
harness = create_full_harness()           # Everything

# ─── Query ─────────────────────────────────
r = await harness.query("Hello")                      # Direct call
r = await harness.query("Research X", use_agent=True) # Agent call
async for chunk in harness.query_stream("..."):       # Streaming
    print(chunk, end="")

# ─── Plug/Unplug ───────────────────────────
harness.use(TieredMemory())                # Add module
harness.remove("agent_framework")          # Remove module

# ─── Lifecycle ─────────────────────────────
await harness.shutdown()                   # Graceful shutdown
```

---

*Built with ❤️ by the Model Harness Team. Questions? See `guidance-library/` for deep dives on every phase.*
