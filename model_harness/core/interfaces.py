"""
Core interface contracts for the Model Harness.

All modules communicate through these Protocol classes,
enabling DI-based plug-and-play without network overhead.

Design Decision (locked):
    - All interfaces use Protocol (structural subtyping), not ABC.
    - Async-first: all primary methods are async.
    - Pydantic models for all DTOs (validation + serialization).
"""

from __future__ import annotations

from typing import (
    Any, AsyncIterator, Callable, Optional, Protocol,
    runtime_checkable,
)
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


# ─── Shared DTOs ────────────────────────────────────────────────────

class MessageRole(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass
class Message:
    """A single message in a conversation."""
    role: MessageRole
    content: str
    tool_call_id: Optional[str] = None
    tool_calls: Optional[list[dict]] = None
    metadata: dict = field(default_factory=dict)


@dataclass
class QueryRequest:
    """Inbound query to the harness."""
    messages: list[Message]
    model_id: Optional[str] = None          # Override routing
    tools: Optional[list[dict]] = None      # OpenAI tool schemas
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    max_tokens: int = 4096
    temperature: float = 0.7
    metadata: dict = field(default_factory=dict)


@dataclass
class QueryResponse:
    """Response from the harness."""
    message: Message
    model_used: str
    tool_calls_made: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    metadata: dict = field(default_factory=dict)


@dataclass
class ModelConfig:
    """Configuration for a single AI model/provider."""
    model_id: str
    provider: str                          # "kimi" | "glm" | "deepseek" | "custom"
    api_base: str
    api_key_env: str                       # Environment variable name for API key
    cost_per_1k_input: float = 0.0
    cost_per_1k_output: float = 0.0
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_structured_output: bool = False
    priority: int = 10                     # Lower = higher priority
    rate_limit_rpm: int = 60
    tags: list[str] = field(default_factory=list)


# ─── Core Interfaces ────────────────────────────────────────────────

@runtime_checkable
class IProviderMesh(Protocol):
    """H1: Multi-provider routing, fallback, load balancing, cost tracking."""

    async def query(
        self, request: QueryRequest, stream: bool = False
    ) -> QueryResponse | AsyncIterator[str]:
        """Route query to best provider and return response."""
        ...

    def register_model(self, config: ModelConfig) -> None:
        """Register a new model/provider in the mesh."""
        ...

    def remove_model(self, model_id: str) -> None:
        """Remove a model from the mesh."""
        ...

    def get_available_models(self) -> list[ModelConfig]:
        """List all registered models with status."""
        ...

    async def health_check(self, model_id: str) -> bool:
        """Check if a specific model is reachable."""
        ...


@runtime_checkable
class IToolSystem(Protocol):
    """H2: Tool registry, schema generation, sandboxed execution, MCP client."""

    def register_tool(
        self,
        fn: Callable,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        version: str = "1.0.0",
        tags: Optional[list[str]] = None,
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ) -> Any:
        """Register a Python function as a callable tool."""
        ...

    def get_openai_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        """Get all registered tools in OpenAI function-calling format."""
        ...

    async def execute(
        self, tool_name: str, arguments: dict, context: dict | None = None
    ) -> dict:
        """Execute a tool by name with given arguments."""
        ...

    async def connect_mcp_server(self, connection: "MCPConnection") -> None:
        """Connect to an external MCP server and import its tools."""
        ...

    async def disconnect_mcp_server(self, server_name: str) -> None:
        """Disconnect from an MCP server."""
        ...


@runtime_checkable
class IAgentFramework(Protocol):
    """H3: ReAct agent loop, planning, state persistence, self-correction."""

    async def run(
        self,
        goal: str,
        *,
        tools: Optional[list[str]] = None,
        max_steps: int = 15,
        session_id: Optional[str] = None,
    ) -> "AgentResult":
        """Run an agent to achieve a goal."""
        ...

    async def run_stream(
        self, goal: str, **kwargs
    ) -> AsyncIterator["AgentStep"]:
        """Run an agent with streaming step updates."""
        ...

    def get_agent_state(self, session_id: str) -> Optional[dict]:
        """Get current state of an agent session."""
        ...

    async def cancel(self, session_id: str) -> bool:
        """Cancel a running agent."""
        ...


@runtime_checkable
class IMemorySystems(Protocol):
    """H4: Three-tier memory — STM, MTM, LTM."""

    # Short-Term Memory (conversation window)
    def stm_write(self, session_id: str, message: Message) -> None:
        """Append message to short-term memory ring buffer."""
        ...

    def stm_read(self, session_id: str, n: int = 50) -> list[Message]:
        """Read recent messages from short-term memory."""
        ...

    # Medium-Term Memory (session-scoped key-value)
    async def mtm_set(self, session_id: str, key: str, value: Any) -> None:
        """Store a key-value pair in medium-term memory."""
        ...

    async def mtm_get(self, session_id: str, key: str) -> Optional[Any]:
        """Retrieve a key-value pair from medium-term memory."""
        ...

    # Long-Term Memory (vector store)
    async def ltm_store(
        self, content: str, metadata: dict | None = None, importance: float = 0.5
    ) -> str:
        """Store content in long-term memory; returns memory ID."""
        ...

    async def ltm_search(
        self, query: str, k: int = 10, filters: dict | None = None
    ) -> list[dict]:
        """Semantic search in long-term memory."""
        ...

    async def ltm_forget(self, memory_id: str) -> bool:
        """Remove a memory from long-term storage."""
        ...

    def clear_session(self, session_id: str) -> None:
        """Clear all memory for a session."""
        ...


@runtime_checkable
class IWorkflowScheduler(Protocol):
    """H5: DAG-based workflow engine with cron/event/webhook scheduling."""

    def register_workflow(self, definition: "WorkflowDefinition") -> str:
        """Register a workflow definition; returns workflow ID."""
        ...

    async def execute(self, workflow_id: str, inputs: dict | None = None) -> "WorkflowResult":
        """Execute a workflow synchronously."""
        ...

    async def schedule_cron(
        self, workflow_id: str, cron_expression: str, inputs: dict | None = None
    ) -> str:
        """Schedule a workflow on a cron schedule; returns job ID."""
        ...

    async def schedule_webhook(
        self, workflow_id: str, path: str, secret: str | None = None
    ) -> str:
        """Expose a workflow via webhook endpoint; returns webhook ID."""
        ...

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a scheduled job."""
        ...

    def get_workflow_status(self, run_id: str) -> Optional[dict]:
        """Get current status of a workflow run."""
        ...


@runtime_checkable
class IUserProfiles(Protocol):
    """H8: User profiles, preference learning, personal memory."""

    async def get_profile(self, user_id: str) -> Optional[dict]:
        """Get a user's profile."""
        ...

    async def update_profile(self, user_id: str, updates: dict) -> None:
        """Update user profile fields."""
        ...

    async def get_preferences(self, user_id: str) -> dict:
        """Get learned user preferences."""
        ...

    async def record_interaction(
        self, user_id: str, query: str, response: str, feedback: str | None = None
    ) -> None:
        """Record a user interaction for preference learning."""
        ...

    async def get_system_prompt_context(self, user_id: str) -> str:
        """Generate personalization context for system prompt."""
        ...


# ─── Agent Framework DTOs ──────────────────────────────────────────

@dataclass
class AgentStep:
    """One step in an agent's reasoning loop."""
    step_number: int
    thought: str
    action: Optional[str] = None
    action_input: Optional[dict] = None
    observation: Optional[str] = None
    status: str = "running"  # running | completed | failed


@dataclass
class AgentResult:
    """Final result from an agent run."""
    success: bool
    answer: str
    steps: list[AgentStep]
    total_steps: int
    tokens_used: int
    cost_usd: float
    session_id: str


# ─── Workflow DTOs ──────────────────────────────────────────────────

class StepType(str, Enum):
    AGENT = "agent"
    TOOL = "tool"
    CONDITION = "condition"
    PARALLEL = "parallel"
    HUMAN_GATE = "human_gate"
    SUB_WORKFLOW = "sub_workflow"
    TRANSFORM = "transform"


@dataclass
class WorkflowStep:
    """A single step in a workflow DAG."""
    id: str
    type: StepType
    config: dict = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    retry_count: int = 0
    timeout_sec: float = 300.0


@dataclass
class WorkflowDefinition:
    """A complete workflow as a DAG of steps."""
    id: str
    name: str
    description: str = ""
    steps: list[WorkflowStep] = field(default_factory=list)
    version: str = "1.0.0"


@dataclass
class WorkflowResult:
    """Result from a workflow execution."""
    workflow_id: str
    run_id: str
    success: bool
    step_results: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


# ─── MCP Connection DTO ────────────────────────────────────────────

class MCPTransport(str, Enum):
    STDIO = "stdio"
    SSE = "sse"


@dataclass
class MCPConnection:
    """Connection parameters for an MCP server."""
    name: str
    transport: MCPTransport = MCPTransport.STDIO
    command: Optional[str] = None          # For stdio: "python -m skills.X"
    url: Optional[str] = None              # For SSE: "https://host/mcp"
    env: dict[str, str] = field(default_factory=dict)
    auto_reconnect: bool = True
    timeout_sec: float = 30.0
