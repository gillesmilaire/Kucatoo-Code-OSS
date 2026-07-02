"""
Core interface contracts for all 8 harness phases (H1–H8).

Each phase defines a Protocol that its implementation must satisfy.
These Protocols enable plug-and-play via dependency injection —
any implementation conforming to the interface can be swapped in.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any, AsyncIterator, Optional, Protocol, runtime_checkable


# ═══════════════════════════════════════════════════════════════
# Shared Enums
# ═══════════════════════════════════════════════════════════════

class MessageRole(str, enum.Enum):
    """Role of a message in a conversation."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class StepType(str, enum.Enum):
    """Type of a workflow step."""
    MODEL = "model"
    TOOL = "tool"
    BRANCH = "branch"
    HUMAN_GATE = "human_gate"
    DELAY = "delay"


class MCPTransport(str, enum.Enum):
    """MCP transport mechanism."""
    STDIO = "stdio"
    SSE = "sse"
    HTTP = "http"


# ═══════════════════════════════════════════════════════════════
# Data Transfer Objects (DTOs)
# ═══════════════════════════════════════════════════════════════

class Message:
    """A single message in a conversation.

    Uses plain __init__ (not dataclass) for maximum Pydantic compatibility
    and forward-references in early Phase 0.
    """
    def __init__(
        self,
        role: MessageRole | str,
        content: str,
        tool_call_id: Optional[str] = None,
        tool_calls: Optional[list[dict]] = None,
        name: Optional[str] = None,
    ):
        self.role = role if isinstance(role, MessageRole) else MessageRole(role)
        self.content = content
        self.tool_call_id = tool_call_id
        self.tool_calls = tool_calls
        self.name = name

    def to_dict(self) -> dict:
        """Convert to OpenAI-compatible message dict."""
        d: dict[str, Any] = {"role": self.role.value, "content": self.content}
        if self.tool_call_id:
            d["tool_call_id"] = self.tool_call_id
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        if self.name:
            d["name"] = self.name
        return d

    def __repr__(self) -> str:
        return f"Message(role={self.role.value!r}, content={self.content!r:.80})"


class QueryRequest:
    """Incoming query to the harness.

    Fields:
        prompt:         The user's input text.
        model_id:       Optional model override. None = use harness default.
        temperature:    Optional temperature override.
        max_tokens:     Optional max output tokens.
        session_id:     Session identifier (enables memory/MTM).
        user_id:        User identifier (enables personalization/H8).
        use_agent:      If True, route through agent framework (H3).
        tools:          Tags or names of tools to make available.
        agent_max_steps: Max reasoning steps if using agent.
        system_prompt:  Optional system prompt override.
        conversation:   Pre-existing conversation messages.
    """
    def __init__(
        self,
        prompt: str = "",
        model_id: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        use_agent: bool = False,
        tools: Optional[list[str]] = None,
        agent_max_steps: Optional[int] = None,
        system_prompt: Optional[str] = None,
        conversation: Optional[list[Message]] = None,
    ):
        self.prompt = prompt
        self.model_id = model_id
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.session_id = session_id
        self.user_id = user_id
        self.use_agent = use_agent
        self.tools = tools or []
        self.agent_max_steps = agent_max_steps
        self.system_prompt = system_prompt
        self.conversation = conversation or []


class QueryResponse:
    """Response from a harness query.

    Fields:
        message:        The assistant's response message.
        model_used:     Which model produced this response.
        cost_usd:       Estimated cost in USD.
        tokens:         Token usage breakdown.
        elapsed_sec:    Wall-clock time of the query.
        tool_calls_made: List of tool calls the agent made (if any).
        tool_results:   Raw results from tool calls.
        routing_decision: Routing metadata from provider mesh (H1).
        estimated:      Whether token counts are estimated (vs. provider-reported).
    """
    def __init__(
        self,
        message: Optional[Message] = None,
        model_used: str = "",
        cost_usd: float = 0.0,
        tokens: Optional[dict[str, int]] = None,
        elapsed_sec: float = 0.0,
        tool_calls_made: Optional[list[str]] = None,
        tool_results: Optional[list[dict]] = None,
        routing_decision: Optional[dict] = None,
        estimated: bool = False,
    ):
        self.message = message or Message(role=MessageRole.ASSISTANT, content="")
        self.model_used = model_used
        self.cost_usd = cost_usd
        self.tokens = tokens or {"prompt": 0, "completion": 0, "total": 0}
        self.elapsed_sec = elapsed_sec
        self.tool_calls_made = tool_calls_made or []
        self.tool_results = tool_results or []
        self.routing_decision = routing_decision
        self.estimated = estimated

    def to_dict(self) -> dict:
        """Serialize to JSON-safe dict."""
        return {
            "message": self.message.to_dict(),
            "model_used": self.model_used,
            "cost_usd": self.cost_usd,
            "tokens": self.tokens,
            "elapsed_sec": self.elapsed_sec,
            "tool_calls_made": self.tool_calls_made,
            "tool_results": self.tool_results,
            "routing_decision": self.routing_decision,
            "estimated": self.estimated,
        }


# ═══════════════════════════════════════════════════════════════
# Standardized Error
# ═══════════════════════════════════════════════════════════════

class HarnessError(Exception):
    """Standardized error across all harness phases.

    Format: {"error": {"code": "...", "message": "...", "phase": "..."}}
    """
    def __init__(
        self,
        code: str,
        message: str,
        phase: str = "unknown",
        details: Optional[dict] = None,
    ):
        self.code = code
        self.message = message
        self.phase = phase
        self.details = details or {}
        super().__init__(f"[{code}] {message}")

    def to_dict(self) -> dict:
        """Return the standardized error JSON."""
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "phase": self.phase,
                "details": self.details,
            }
        }

    def __repr__(self) -> str:
        return f"HarnessError(code={self.code!r}, phase={self.phase!r})"


# ═══════════════════════════════════════════════════════════════
# MCP Connection Descriptor
# ═══════════════════════════════════════════════════════════════

class MCPConnection:
    """Describes how to connect to an MCP satellite server."""
    def __init__(
        self,
        name: str,
        transport: MCPTransport | str = MCPTransport.STDIO,
        command: Optional[str] = None,
        url: Optional[str] = None,
        timeout_sec: float = 30.0,
    ):
        self.name = name
        self.transport = transport if isinstance(transport, MCPTransport) else MCPTransport(transport)
        self.command = command
        self.url = url
        self.timeout_sec = timeout_sec

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "transport": self.transport.value,
            "command": self.command,
            "url": self.url,
            "timeout_sec": self.timeout_sec,
        }


# ═══════════════════════════════════════════════════════════════
# Workflow DTOs
# ═══════════════════════════════════════════════════════════════

class WorkflowStep:
    """A single step in a DAG workflow."""
    def __init__(
        self,
        id: str,
        type: StepType | str = StepType.MODEL,
        config: Optional[dict] = None,
        depends_on: Optional[list[str]] = None,
        condition: Optional[str] = None,
    ):
        self.id = id
        self.type = type if isinstance(type, StepType) else StepType(type)
        self.config = config or {}
        self.depends_on = depends_on or []
        self.condition = condition

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type.value,
            "config": self.config,
            "depends_on": self.depends_on,
            "condition": self.condition,
        }


class WorkflowDefinition:
    """Definition of a complete DAG workflow."""
    def __init__(
        self,
        id: str,
        name: str = "",
        description: str = "",
        steps: Optional[list[WorkflowStep]] = None,
    ):
        self.id = id
        self.name = name
        self.description = description
        self.steps = steps or []

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "steps": [s.to_dict() for s in self.steps],
        }


# ═══════════════════════════════════════════════════════════════
# Phase Protocol Interfaces (AC-0.1)
# ═══════════════════════════════════════════════════════════════

@runtime_checkable
class IProviderMesh(Protocol):
    """H1: Provider Mesh — multi-provider routing & management.

    In scope: Model routing, fallback chains, cost tracking, load balancing,
              circuit breakers, health checks.
    Out of scope: Tool execution, agent reasoning, memory storage.
    """

    async def query(
        self,
        prompt: str,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Route a query to the best model and stream response chunks."""
        ...

    async def query_complete(
        self,
        prompt: str,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> QueryResponse:
        """Route a query and return a complete QueryResponse."""
        ...

    def get_available_models(self) -> list[ModelConfig]:
        """Return all registered and available model configurations."""
        ...

    async def health_check(self, model_id: str) -> bool:
        """Check if a specific model/provider is healthy."""
        ...


@runtime_checkable
class IToolSystem(Protocol):
    """H2: Tool System — registry, schema generation, sandboxed execution.

    In scope: Tool registration, JSON Schema generation, argument validation,
              sandboxed execution, MCP client, tool versioning.
    Out of scope: Agent reasoning loop, model selection.
    """

    def register_tool(
        self,
        fn: Any = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[list[str]] = None,
        version: str = "1.0.0",
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ) -> Any:
        """Register a Python function as an AI-callable tool."""
        ...

    def list_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        """List all registered tools, optionally filtered by tags."""
        ...

    def get_openai_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        """Get tools in OpenAI function-calling format."""
        ...

    async def execute_tool(self, name: str, arguments: dict) -> dict:
        """Execute a tool by name with the given arguments."""
        ...

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """Connect to an MCP satellite server (H6/H7)."""
        ...


@runtime_checkable
class IAgentFramework(Protocol):
    """H3: Agent Framework — ReAct reasoning loop.

    In scope: ReAct reasoning loop, planning, self-correction, multi-step tool use,
              state machine, max-step limits.
    Out of scope: Tool execution mechanics, model routing, memory storage.
    """

    async def run(
        self,
        prompt: str,
        tools: Optional[list[str]] = None,
        max_steps: int = 15,
        conversation: Optional[list[Message]] = None,
        **kwargs: Any,
    ) -> QueryResponse:
        """Run the agent reasoning loop and return the final response."""
        ...

    def get_state(self) -> dict:
        """Return current agent state for introspection/debugging."""
        ...


@runtime_checkable
class IMemorySystems(Protocol):
    """H4: Memory Systems — three-tier memory.

    In scope: STM (conversation buffer), MTM (session key-value), LTM (vector store).
    Out of scope: User profiles (H8), domain knowledge (H7).
    """

    # STM
    def stm_write(self, session_id: str, message: Message) -> None:
        """Write a message to short-term conversation memory."""
        ...

    def stm_read(self, session_id: str) -> list[Message]:
        """Read conversation history for a session."""
        ...

    # MTM
    async def mtm_set(self, session_id: str, key: str, value: Any, ttl_sec: Optional[int] = None) -> None:
        """Set a session-scoped key-value pair."""
        ...

    async def mtm_get(self, session_id: str, key: str) -> Optional[Any]:
        """Get a session-scoped value."""
        ...

    # LTM
    async def ltm_store(self, content: str, metadata: Optional[dict] = None, importance: float = 0.5) -> str:
        """Store content in long-term vector memory."""
        ...

    async def ltm_search(self, query: str, k: int = 5) -> list[dict]:
        """Semantic search over long-term memory."""
        ...


@runtime_checkable
class IWorkflowScheduler(Protocol):
    """H5: Workflow Scheduler — DAG execution + cron triggers.

    In scope: DAG definition & execution, branching, cron/event/webhook triggers,
              human-in-the-loop gates.
    Out of scope: Agent reasoning loop, model routing.
    """

    def register_workflow(self, workflow: WorkflowDefinition) -> None:
        """Register a workflow definition."""
        ...

    async def execute_workflow(self, workflow_id: str, context: Optional[dict] = None) -> dict:
        """Execute a workflow by ID. Returns execution results."""
        ...

    def schedule_workflow(self, workflow_id: str, cron_expression: str) -> str:
        """Schedule a workflow on a cron trigger. Returns schedule ID."""
        ...

    def list_workflows(self) -> list[WorkflowDefinition]:
        """List all registered workflows."""
        ...


@runtime_checkable
class ISkillLibrary(Protocol):
    """H6: Skills Library — MCP satellite servers for composable skills.

    Architecture: MCP satellites (not in-process). The harness core connects
    outward to skill servers via MCP protocol.

    In scope: Skill discovery, versioned skill packages, MCP tool integration.
    Out of scope: Tool execution mechanics (delegated to H2), model routing.
    """

    def list_skills(self) -> list[dict]:
        """List all available skills across connected MCP servers."""
        ...

    def get_skill(self, skill_id: str) -> Optional[dict]:
        """Get details of a specific skill."""
        ...

    async def invoke_skill(self, skill_id: str, arguments: dict) -> dict:
        """Invoke a skill via its MCP server."""
        ...


@runtime_checkable
class IDomainKit(Protocol):
    """H7: Domain Adaptation — MCP resource servers for domain knowledge.

    Architecture: MCP satellites (not in-process). Each domain kit runs as
    an independent MCP server exposing resources (documents) and prompts.

    In scope: RAG, domain detection, prompt libraries, knowledge indexing.
    Out of scope: User personalization (H8), tool execution (H2).
    """

    def detect_domain(self, query: str) -> Optional[str]:
        """Detect the domain of a query (e.g., 'legal', 'medical', 'code')."""
        ...

    def list_domains(self) -> list[str]:
        """List all available domain kits."""
        ...

    async def get_context(self, domain: str, query: str, k: int = 5) -> list[dict]:
        """Get relevant context from domain knowledge for a query."""
        ...

    def get_domain_prompt(self, domain: str) -> Optional[str]:
        """Get the system prompt template for a domain."""
        ...


@runtime_checkable
class IUserProfiles(Protocol):
    """H8: User Personalization — profiles, preferences, interaction history.

    In scope: User profiles, preference learning, personal memory, custom skills.
    Out of scope: Session memory (H4 STM/MTM), domain knowledge (H7).
    """

    async def create_profile(
        self,
        user_id: str,
        display_name: str = "",
        preferences: Optional[dict] = None,
    ) -> dict:
        """Create a new user profile."""
        ...

    async def get_profile(self, user_id: str) -> Optional[dict]:
        """Retrieve a user profile."""
        ...

    async def record_interaction(
        self,
        user_id: str,
        query: str,
        response: str,
        feedback: Optional[str] = None,
        model_used: Optional[str] = None,
    ) -> None:
        """Record a user interaction for preference learning."""
        ...

    async def get_system_prompt_context(self, user_id: str) -> dict:
        """Get personalization context to inject into system prompt."""
        ...
