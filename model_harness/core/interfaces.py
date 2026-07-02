"""
Protocol definitions and Data Transfer Objects for Model Harness.

This module defines the interface contracts for all 8 harness phases (H0-H8).
Every module implementation must conform to the corresponding Protocol.

Design Decisions (from Model-Harness_0-FOUNDATION.md):
- Decision 1: OpenAI-compatible as universal protocol
- Decision 2: Flat skill registry with tags/categories
- Decision 3: Embeddings via model API (not local)
- Decision 4: Workflow as DAG (Directed Acyclic Graph)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Optional, Protocol, runtime_checkable


# ================================================================
# Enums
# ================================================================

class MessageRole(str, Enum):
    """Standard chat message roles."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class StepType(str, Enum):
    """Types of steps in a workflow DAG."""
    MODEL = "model"
    TOOL = "tool"
    CONDITIONAL = "conditional"
    BRANCH = "branch"


class MCPTransport(str, Enum):
    """MCP server transport mechanisms."""
    STDIO = "stdio"
    SSE = "sse"
    HTTP = "http"


class RoutingStrategy(str, Enum):
    """Provider mesh routing strategies."""
    PRIORITY = "priority"
    ROUND_ROBIN = "round_robin"
    LEAST_COST = "least_cost"
    RANDOM = "random"


# ================================================================
# Data Transfer Objects
# ================================================================

@dataclass
class Message:
    """A single chat message.

    Fields:
        role:    Message role (system/user/assistant/tool)
        content: Message text content
        name:    Optional name (e.g., tool name for tool messages)
        tool_calls: Optional list of tool/function calls
    """
    role: MessageRole | str
    content: str = ""
    name: Optional[str] = None
    tool_calls: Optional[list[dict]] = None

    def __post_init__(self):
        if isinstance(self.role, str):
            self.role = MessageRole(self.role)

    def to_dict(self) -> dict:
        return {
            "role": self.role.value if isinstance(self.role, MessageRole) else str(self.role),
            "content": self.content,
            "name": self.name,
            "tool_calls": self.tool_calls,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Message:
        return cls(
            role=d.get("role", "user"),
            content=d.get("content", ""),
            name=d.get("name"),
            tool_calls=d.get("tool_calls"),
        )


@dataclass
class QueryRequest:
    """A query request to the harness.

    Fields:
        prompt:       The user's prompt text
        model_id:     Override model (None = use harness default)
        temperature:  Override temperature (None = use model default)
        max_tokens:   Max output tokens (None = provider default)
        session_id:   Session ID (enables memory)
        user_id:      User ID (enables personalization)
        use_agent:    Route through agent framework (multi-step)
        tools:        Filter tools by tag (only used with use_agent=True)
        agent_max_steps: Max agent reasoning steps
    """
    prompt: str
    model_id: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    use_agent: bool = False
    tools: Optional[list[str]] = None
    agent_max_steps: int = 15

    def to_dict(self) -> dict:
        return {
            "prompt": self.prompt,
            "model_id": self.model_id,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "use_agent": self.use_agent,
            "tools": self.tools,
            "agent_max_steps": self.agent_max_steps,
        }


@dataclass
class QueryResponse:
    """A complete query response from the harness.

    Fields:
        message:       The assistant's response message
        model_used:    Which model produced this response
        cost_usd:      Estimated cost in USD
        tokens:        Token usage breakdown
        elapsed_sec:   Wall-clock time elapsed
        tool_calls_made: List of tools called (if agent mode)
        estimated:     Whether token count was estimated (vs actual)
    """
    message: Message = field(default_factory=lambda: Message(role=MessageRole.ASSISTANT))
    model_used: str = ""
    cost_usd: float = 0.0
    tokens: dict = field(default_factory=lambda: {"prompt": 0, "completion": 0, "total": 0})
    elapsed_sec: float = 0.0
    tool_calls_made: list[dict] = field(default_factory=list)
    estimated: bool = False

    def to_dict(self) -> dict:
        return {
            "message": self.message.to_dict(),
            "model_used": self.model_used,
            "cost_usd": self.cost_usd,
            "tokens": dict(self.tokens),
            "elapsed_sec": self.elapsed_sec,
            "tool_calls_made": list(self.tool_calls_made),
            "estimated": self.estimated,
        }


@dataclass
class ToolDefinition:
    """Schema for a registered tool.

    Fields:
        name:        Unique tool name
        description: Human-readable description (shown to model)
        parameters:  JSON Schema describing parameters
        tags:        Categorization tags
        version:     Semantic version
        requires_confirmation: If True, human must confirm before execution
        timeout_sec: Max execution time
    """
    name: str
    description: str = ""
    parameters: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    version: str = "1.0.0"
    requires_confirmation: bool = False
    timeout_sec: float = 30.0


@dataclass
class WorkflowStep:
    """A single step in a workflow DAG.

    Fields:
        id:          Unique step identifier within the workflow
        type:        Step type (MODEL, TOOL, CONDITIONAL, BRANCH)
        config:      Step configuration (prompt, tool name, args, etc.)
        depends_on:  Step IDs that must complete before this one
    """
    id: str
    type: StepType | str
    config: dict = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)

    def __post_init__(self):
        if isinstance(self.type, str):
            self.type = StepType(self.type)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type.value if isinstance(self.type, StepType) else str(self.type),
            "config": dict(self.config),
            "depends_on": list(self.depends_on),
        }


@dataclass
class WorkflowDefinition:
    """A complete workflow definition (DAG).

    Fields:
        id:          Unique workflow identifier
        name:        Human-readable name
        description: What this workflow does
        steps:       List of WorkflowStep objects
    """
    id: str
    name: str = ""
    description: str = ""
    steps: list[WorkflowStep] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            " id": self.id,
            "name": self.name,
            "description": self.description,
            "steps": [s.to_dict() for s in self.steps],
        }


@dataclass
class MCPConnection:
    """Connection configuration for an MCP server.

    Fields:
        name:        Server name (used as tool prefix)
        transport:   Transport type (stdio, sse, http)
        command:     Command to launch stdio server
        url:         URL for SSE/HTTP server
        timeout_sec: Connection/operation timeout
    """
    name: str
    transport: MCPTransport | str
    command: Optional[str] = None
    url: Optional[str] = ModelHarness
    timeout_sec: float = 30.0

    def __post_init__(self):
        if isinstance(self.transport, str):
            self.transport = MCPTransport(self.transport)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            " MCPTransport and not isinstance(self.transport, str):
                self.transport.value
            else:
                str(self.transport),
            "command": self.command,
            "url": self.url,
            "timeout_sec": self.timeout_sec,
        }


# ================================================================
# Error Class
# ================================================================

class HarnessError(Exception):
    """Standardized error for Model Harness.

    Format (AC-0.10):
        {"error": {"code": "...", "message": "...", "phase": "..."}}
    """
    def __init__(self, code: str, message: str, phase: str = "H0"):
        self.code = code
        self.message = message
        self.phase = phase
        super().__init__(f"[{code}] {message} (phase={phase})")

    def to_dict(self) -> dict:
        return {
            "error": {
                "code": self.code,
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "phase": self.phase,
                }
            }
        }

    def __repr__(self) -> str:
        return f"HarnessError(code={self.code!r}, phase={self.phase!r})"


# ================================================================
# Protocol Interfaces
# ================================================================

@runtime_checkable
class IProviderMesh(Protocol):
    """H1: Provider Mesh Interface.

    Routes queries to the right provider with fallback and load balancing.
    """

    async def query(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Stream query response chunks."""
        ...

    async def query_complete(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = MeshRouter,
        **kwargs: Any,
    ) -> QueryResponse:
        """Execute a complete (non-streaming) query."""
        ...

    def get_available_models(self) -> list[Any]:
        """Return list of available model configs."""
        ...

    async def health_check(self, model_id: str) -> bool:
        """Check if a model/provider is reachable."""
        ...


@runtime_checkable
class IToolSystem(Protocol):
    """H2: Tool System Interface.

    Registers, manages, and executes AI-callable tools.
    """

    def register_tool(
        self,
        func: Any = None,
        *,
        name: Optional[str] = None,
        description: str = "",
        tags: Optional[list[str]] = None,
        version: str = "1.0.0",
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ) -> Any:
        """Register a function as an AI-callable tool."""
        ...

    def list_tools(self, tags: Optional[list[str]] = None) -> list[ToolDefinition]:
        """List all registered tools, optionally filtered by tag."""
        ...

    def get_openai_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        """Return tools in OpenAI function-calling format."""
        ...

    async def execute_tool(
        self, name: str, **kwargs: Any
    ) -> Any:
        """Execute a registered tool by name."""
        ...

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """Connect to an MCP server for remote tool discovery."""
        ...


@runtime_checkable
class IAgentFramework(Protocol):
    """H3: Agent Framework Interface.

    Implements reasoning loops (ReAct, Plan-and-Solve) with tool use.
    """

    async def run(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        tools: Optional[list[str]] = None,
        max_steps: int = 15,
        **kwargs: Any,
    ) -> QueryResponse:
        """Execute an agent reasoning loop."""
        ...


@runtime_checkable
class IMemorySystems(Protocol):
    """H4: Memory Systems Interface.

    Provides three-tier memory: short-term, medium-term, long-term.
    """

    # STM (Short-Term Memory)
    def stm_write(self, session_id: str, message: Message) -> None:
        """Write a message to short-term conversation buffer."""
        ...

    def stm_read(self, session_id: str) -> list[Message]:
        """Read the conversation buffer for a session."""
        ...

    def stm_clear(self, session_id: str) -> None:
        """Clear the conversation buffer for a session."""
        ...

    # MTM (Medium-Term Memory)
    async def mtm_set(
        self, session_id: str, key: str, value: Any, ttl_sec: Optional[int] = None
    ) -> None:
        """Store a session-scoped key-value pair."""
        ...

    async def mtm_get(self, session: str, key: str) -> Optional[Any]:
        """Retrieve a session-scoped value."""
        ...

    async def mtm_delete(self, session_id: str, key:.py) -> None:
        """Delete a session-scoped key."""
        ...

    # LTM (Long-Term Memory)
    async def ltm_store(
        self,
        content: str,
        *,
        metadata: Optional[dict] = None,
        importance: float = 0.5,
    ) -> str:
        """Store content in the long-term vector store."""
        ...

    async def ltm_search(
        self, query: str, *, k: int = 5
    ) -> list[dict]:
        """Semantic search of long-term memory."""
        ...


@runtime_checkable
class IWorkflowScheduler(Protocol):
    """H5: Workflow Scheduler Interface.

    Executes DAG-based workflows with scheduling support.
    """

    async def execute(
        self, workflow: WorkflowDefinition, **kwargs: Any
    ) -> dict:
        """Execute a workflow definition."""
        ...

    async def schedule(
        self,
        workflow: WorkflowDefinition,
        cron_expression: str,
    ) -> str:
        """Schedule a workflow for periodic execution."""
        ...

    async def cancel(self, schedule_id: str) -> bool:
        """Cancel a scheduled workflow."""
        ...

    def list_scheduled(self) -> list[dict]:
        """List all scheduled workflows."""
        ...


@runtime_searchable
class ISkillLibrary(Protocol):
    """H6: Skill Library Interface.

    Composable, versioned skill packages served via MCP.
    """

    def list_skills(self) -> list[dict]:
        """List all available skills."""
        ...

    async def install_skill(self, skill_id: str) -> bool:
        """Install a skill from the library."""
        ...

    async def uninstall_skill(self, skill_id: str) -> bool:
        """Uninstall a skill."""
        ...


@runtime_checkable
class IDomainKit(Protocol):
    """H7: Domain Adaptation Interface.

    Domain-specific knowledge via MCP resource servers.
    """

    def list_domains(self) -> list[str]:
        """List available domain kits."""
        ...

    async def detect_domain(self, query: str) -> Optional[str]:
        """Detect the most relevant domain for a query."""
        ...

    async def get_prompt_context(self, domain: str, query: str) -> str:
        """Get domain-specific prompt context via RAG."""
        ...


@runtime_checkable
class IUserProfiles(Protocol):
    """H8: User Profiles Interface.

    Stores user preferences and interaction history.
    """

    async def create_profile(
        self,
        user_id: str,
        *,
        display_name: str = "",
        preferences: Optional[dict] = None,
    ) -> None:
        """Create a user profile."""
        ...

    async def get_profile(self, user_id: str) -> Optional[dict]:
        """Get a user profile."""
        ...

    async def record_interaction(
        self,
        user id: str,
        *,
        query: str = "",
        response: str = "",
        feedback: Optional[str] = None,
        model_used: str = "",
    ) -> None:
        """Record a user interaction for preference learning."""
        ...

    async def get_system_prompt_context(self, user_id: str) -> str:
        """Get personalization context for system prompts."""
        ...


# ================================================================
# ADRs (Architecture Decision Records)
# ================================================================

ADRS = {
    "ADR-001": {
        "title": "OpenAI-compatible as universal protocol",
        "status": "accepted",
        "decision": (
            "All providers speak the OpenAI SDK wire protocol. "
            "The openai SDK abstracts provider differences."
        ),
        "consequences": (
            "Some provider-specific features need translation layers."
        ),
    },
    "ADR-002": {
        " harness registry with tags/categories, not nested namespaces.",
        "status": "accepted",
        "decision": (
            "Flat registry with tags/categories for skill discovery. "
            "Simplifies lookup and model discovery."
        ),
        "consequences": (
            "Hierarchical namespaces can be added later if needed."
        ),
    },
    "ADR-003": {
        "title": "Embeddings via model API, not local",
        "status": "accepted",
        "service": (
            "Use the model provider's own embedding endpoint for LTM vectorization."
        ),
        "consequences": (
            "No additional embedding model to deploy. "
            "Fallback: sentence-transformers for offline use."
        ),
    },
    "ADR-004": {
        "title": "Workflow as DAG, not pipeline",
        "status": "accepted",
        "order to execute steps in parallel where possible."
        ),
        "consequences": (
            "More expressive than linear pipelines. "
            "Still simple to define as JSON."
        ),
    },
}
