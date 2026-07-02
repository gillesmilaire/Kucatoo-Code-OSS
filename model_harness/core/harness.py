"""
ModelHarness — the central composer that wires all modules together.

This is the main entry point. It uses dependency injection to
compose the provider mesh, tool system, agent framework, memory,
workflow scheduler, and user profiles into a unified orchestration layer.

Plug-and-play: swap any module by providing a different implementation
of the corresponding Protocol interface.
"""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

from model_harness.core.config import HarnessConfig
from model_harness.core.interfaces import (
    IProviderMesh,
    IToolSystem,
    IAgentFramework,
    IMemorySystems,
    IWorkflowScheduler,
    IUserProfiles,
    QueryRequest,
    QueryResponse,
    Message,
    MessageRole,
)

logger = logging.getLogger(__name__)


class ModelHarness:
    """
    Central orchestrator for the Model Harness.

    Composes all phase modules via dependency injection.
    Modules can be swapped independently as long as they
    implement the corresponding Protocol interface.

    Usage:
        harness = ModelHarness(
            provider_mesh=ProviderMesh(config.providers),
            tool_system=ToolSystem(),
            agent_framework=ReActFramework(),
            memory_systems=TieredMemory(config.memory),
        )
        response = await harness.query("Hello, world!")
    """

    def __init__(
        self,
        *,
        provider_mesh: IProviderMesh,
        tool_system: IToolSystem | None = None,
        agent_framework: IAgentFramework | None = None,
        memory_systems: IMemorySystems | None = None,
        workflow_scheduler: IWorkflowScheduler | None = None,
        user_profiles: IUserProfiles | None = None,
        config: HarnessConfig | None = None,
    ):
        """
        Initialize the harness with its component modules.

        Only provider_mesh is required. All other modules are optional
        and can be added later via the `use()` method.

        Args:
            provider_mesh: Required — routes queries to AI providers
            tool_system: Optional — tool registry and execution
            agent_framework: Optional — agent reasoning loop
            memory_systems: Optional — STM/MTM/LTM memory
            workflow_scheduler: Optional — DAG workflow engine
            user_profiles: Optional — user personalization
            config: Optional — harness configuration
        """
        self._provider_mesh = provider_mesh
        self._tool_system = tool_system
        self._agent_framework = agent_framework
        self._memory_systems = memory_systems
        self._workflow_scheduler = workflow_scheduler
        self._user_profiles = user_profiles
        self.config = config or HarnessConfig()

        self._initialized = False

        logger.info(
            "ModelHarness created | mesh=%s tools=%s agent=%s memory=%s "
            "workflow=%s profiles=%s",
            type(provider_mesh).__name__ if provider_mesh else "none",
            type(tool_system).__name__ if tool_system else "none",
            type(agent_framework).__name__ if agent_framework else "none",
            type(memory_systems).__name__ if memory_systems else "none",
            type(workflow_scheduler).__name__ if workflow_scheduler else "none",
            type(user_profiles).__name__ if user_profiles else "none",
        )

    # ─── Module Management ──────────────────────────────────────

    def use(self, module: object) -> "ModelHarness":
        """
        Plug in a module after construction. Returns self for chaining.

        The module type is auto-detected via Protocol checking.

        Example:
            harness.use(ReActFramework()).use(TieredMemory())
        """
        if isinstance(module, IToolSystem):
            self._tool_system = module
            logger.info("Plugged in: ToolSystem → %s", type(module).__name__)
        elif isinstance(module, IAgentFramework):
            self._agent_framework = module
            logger.info("Plugged in: AgentFramework → %s", type(module).__name__)
        elif isinstance(module, IMemorySystems):
            self._memory_systems = module
            logger.info("Plugged in: MemorySystems → %s", type(module).__name__)
        elif isinstance(module, IWorkflowScheduler):
            self._workflow_scheduler = module
            logger.info("Plugged in: WorkflowScheduler → %s", type(module).__name__)
        elif isinstance(module, IUserProfiles):
            self._user_profiles = module
            logger.info("Plugged in: UserProfiles → %s", type(module).__name__)
        else:
            raise TypeError(
                f"Cannot plug in {type(module).__name__}: "
                f"does not implement any known harness Protocol"
            )
        return self

    def remove(self, module_type: str) -> "ModelHarness":
        """Remove a module by type name. Returns self for chaining."""
        mapping = {
            "tool_system": "_tool_system",
            "agent_framework": "_agent_framework",
            "memory_systems": "_memory_systems",
            "workflow_scheduler": "_workflow_scheduler",
            "user_profiles": "_user_profiles",
        }
        if module_type not in mapping:
            raise ValueError(f"Unknown module type: {module_type}. Valid: {list(mapping)}")
        setattr(self, mapping[module_type], None)
        logger.info("Removed module: %s", module_type)
        return self

    # ─── Query Interface ────────────────────────────────────────

    async def query(
        self,
        content: str,
        *,
        model_id: str | None = None,
        tools: list[str] | None = None,       # Tool names to make available
        user_id: str | None = None,
        session_id: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        use_agent: bool = False,
        agent_max_steps: int = 15,
    ) -> QueryResponse:
        """
        Send a query to the harness.

        If use_agent=True and an agent framework is plugged in,
        the query goes through the agent reasoning loop with tools.

        Otherwise, it's a direct model call via the provider mesh.

        Args:
            content: The user's message text
            model_id: Override model selection
            tools: Tool names to make available to the model/agent
            user_id: User identifier for personalization
            session_id: Session identifier for memory context
            max_tokens: Maximum response tokens
            temperature: Model temperature
            use_agent: Route through agent framework
            agent_max_steps: Maximum agent reasoning steps

        Returns:
            QueryResponse with the model's answer
        """
        from model_harness.core.interfaces import QueryRequest, Message

        self._ensure_initialized()

        # Build messages
        messages = [Message(role=MessageRole.USER, content=content)]

        # Inject memory context if available
        if session_id and self._memory_systems:
            history = self._memory_systems.stm_read(session_id, n=20)
            if history:
                # Prepend history as context
                messages = history + messages

        # Inject user personalization if available
        if user_id and self._user_profiles:
            profile_context = await self._user_profiles.get_system_prompt_context(user_id)
            if profile_context:
                messages.insert(0, Message(role=MessageRole.SYSTEM, content=profile_context))

        # Resolve tools
        openai_tools: list[dict] | None = None
        if tools and self._tool_system:
            openai_tools = self._tool_system.get_openai_tools(tags=tools)

        # Agent path
        if use_agent and self._agent_framework:
            if not self._tool_system:
                raise RuntimeError("Agent mode requires a ToolSystem to be plugged in")

            result = await self._agent_framework.run(
                goal=content,
                tools=tools,
                max_steps=agent_max_steps,
                session_id=session_id,
            )

            response = QueryResponse(
                message=Message(role=MessageRole.ASSISTANT, content=result.answer),
                model_used="agent",  # Will be enriched
                tool_calls_made=result.total_steps,
                tokens_used=result.tokens_used,
                cost_usd=result.cost_usd,
            )
        else:
            # Direct model call
            request = QueryRequest(
                messages=messages,
                model_id=model_id,
                tools=openai_tools,
                user_id=user_id,
                session_id=session_id,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            response = await self._provider_mesh.query(request)

        # Store in memory
        if session_id and self._memory_systems:
            self._memory_systems.stm_write(session_id, messages[-1])  # user message
            self._memory_systems.stm_write(session_id, response.message)  # assistant response

        # Record interaction for preference learning
        if user_id and self._user_profiles:
            await self._user_profiles.record_interaction(
                user_id=user_id,
                query=content,
                response=response.message.content,
            )

        return response

    async def query_stream(
        self,
        content: str,
        *,
        model_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        **kwargs,
    ) -> AsyncIterator[str]:
        """
        Stream a query response token by token.

        Note: Streaming with agent mode is not yet supported.
        """
        self._ensure_initialized()

        messages = [Message(role=MessageRole.USER, content=content)]

        # Inject memory
        if session_id and self._memory_systems:
            history = self._memory_systems.stm_read(session_id, n=20)
            if history:
                messages = history + messages

        request = QueryRequest(
            messages=messages,
            model_id=model_id,
            user_id=user_id,
            session_id=session_id,
            **kwargs,
        )

        full_response = []
        async for chunk in self._provider_mesh.query(request, stream=True):
            full_response.append(chunk)
            yield chunk

        # Store complete response in memory
        if session_id and self._memory_systems:
            self._memory_systems.stm_write(
                session_id,
                Message(role=MessageRole.ASSISTANT, content="".join(full_response)),
            )

    # ─── Lifecycle ──────────────────────────────────────────────

    async def initialize(self) -> None:
        """Initialize all plugged-in modules."""
        if self._initialized:
            return

        self.config.ensure_directories()

        # Initialize MCP connections if tool system supports it
        if self._tool_system and self.config.mcp.enabled:
            for server_cfg in self.config.mcp.servers:
                from model_harness.core.interfaces import MCPConnection, MCPTransport
                conn = MCPConnection(
                    name=server_cfg["name"],
                    transport=MCPTransport(server_cfg.get("transport", "stdio")),
                    command=server_cfg.get("command"),
                    url=server_cfg.get("url"),
                    timeout_sec=server_cfg.get("timeout_sec", 30.0),
                )
                try:
                    await self._tool_system.connect_mcp_server(conn)
                    logger.info("Connected to MCP server: %s", conn.name)
                except Exception as e:
                    logger.warning("Failed to connect MCP server %s: %s", conn.name, e)

        self._initialized = True
        logger.info("ModelHarness initialized")

    async def shutdown(self) -> None:
        """Gracefully shut down all modules."""
        logger.info("ModelHarness shutting down...")
        self._initialized = False

    def _ensure_initialized(self) -> None:
        """Lazy initialization on first use."""
        if not self._initialized:
            import warnings
            warnings.warn(
                "Harness was not explicitly initialized. "
                "Call 'await harness.initialize()' before querying.",
                DeprecationWarning,
                stacklevel=2,
            )
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop and loop.is_running():
                raise RuntimeError(
                    "Harness not initialized. Call 'await harness.initialize()' "
                    "before using query methods."
                )
            elif loop:
                loop.run_until_complete(self.initialize())
            else:
                asyncio.run(self.initialize())

    # ─── Property Accessors ─────────────────────────────────────

    @property
    def provider_mesh(self) -> IProviderMesh:
        """The provider mesh (H1)."""
        return self._provider_mesh

    @property
    def tool_system(self) -> IToolSystem | None:
        """The tool system (H2), if plugged in."""
        return self._tool_system

    @property
    def agent_framework(self) -> IAgentFramework | None:
        """The agent framework (H3), if plugged in."""
        return self._agent_framework

    @property
    def memory_systems(self) -> IMemorySystems | None:
        """The memory systems (H4), if plugged in."""
        return self._memory_systems

    @property
    def workflow_scheduler(self) -> IWorkflowScheduler | None:
        """The workflow scheduler (H5), if plugged in."""
        return self._workflow_scheduler

    @property
    def user_profiles(self) -> IUserProfiles | None:
        """The user profiles (H8), if plugged in."""
        return self._user_profiles

    @property
    def is_initialized(self) -> bool:
        """Whether the harness has been initialized."""
        return self._initialized

    @property
    def capabilities(self) -> dict:
        """Report which capabilities are currently available."""
        return {
            "provider_mesh": type(self._provider_mesh).__name__,
            "tool_system": type(self._tool_system).__name__ if self._tool_system else None,
            "agent_framework": type(self._agent_framework).__name__ if self._agent_framework else None,
            "memory_systems": type(self._memory_systems).__name__ if self._memory_systems else None,
            "workflow_scheduler": type(self._workflow_scheduler).__name__ if self._workflow_scheduler else None,
            "user_profiles": type(self._user_profiles).__name__ if self._user_profiles else None,
            "initialized": self._initialized,
        }
