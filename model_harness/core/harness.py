"""
Central orchestrator for Model Harness.

The ModelHarness class composes all phase modules (H1-H8) via
dependency injection. In Phase 0, it provides:
  - Provider registry (model configs)
  - Status reporting
  - Module plug-and-play (.use() / .remove())
  - Lifecycle management (initialize / shutdown)

Future phases add real query execution via the plugged modules.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, AsyncIterator, Optional

from model_harness.core.config import (
    DEFAULT_PROVIDERS,
    HarnessConfig,
    ProviderConfig,
)
from model_harness.core.interfaces import (
    HarnessError,
    IAgentFramework,
    IDomainKit,
    IMemorySystems,
    IProviderMesh,
    ISkillLibrary,
    IToolSystem,
    IUserProfiles,
    IWorkflowScheduler,
    Message,
    MessageRole,
    QueryRequest,
    QueryResponse,
)


class ModelHarness:
    """Central orchestrator for the Model Harness system.

    Composes all phase modules through dependency injection.
    Each module slot can hold any implementation conforming to
    the corresponding Protocol interface.

    Usage:
        # Minimal
        harness = ModelHarness()
        print(harness.status())

        # With config
        from model_harness.core.config import HarnessConfig
        config = HarnessConfig(default_model="deepseek-v4-pro")
        harness = ModelHarness(config=config)

        # Plug in a module (future phases)
        # harness.use(my_provider_mesh)
        # harness.use(my_tool_system)

        # Query (Phase 1+)
        # response = await harness.query("Hello!")
    """

    # Module slot names (all lowercase, used as keys)
    SLOT_PROVIDER_MESH = "provider_mesh"
    SLOT_TOOL_SYSTEM = "tool_system"
    SLOT_AGENT_FRAMEWORK = "agent_framework"
    SLOT_MEMORY_SYSTEMS = "memory_systems"
    SLOT_WORKFLOW_SCHEDULER = "workflow_scheduler"
    SLOT_SKILL_LIBRARY = "skill_library"
    SLOT_DOMAIN_KIT = "domain_kit"
    SLOT_USER_PROFILES = "user_profiles"

    def __init__(
        self,
        config: Optional[HarnessConfig] = None,
        *,
        providers: Optional[list[ProviderConfig]] = None,
        provider_mesh: Optional[IProviderMesh] = None,
        tool_system: Optional[IToolSystem] = None,
        agent_framework: Optional[IAgentFramework] = None,
        memory_systems: Optional[IMemorySystems] = None,
        workflow_scheduler: Optional[IWorkflowScheduler] = None,
        skill_library: Optional[ISkillLibrary] = None,
        domain_kit: Optional[IDomainKit] = None,
        user_profiles: Optional[IUserProfiles] = None,
    ):
        self.config = config or HarnessConfig(providers=providers or list(DEFAULT_PROVIDERS))
        if providers:
            self.config.providers = providers

        # Provider registry: model_id -> ProviderConfig
        self.registry: dict[str, ProviderConfig] = {}
        for p in self.config.providers:
            self.registry[p.model_id] = p

        # Module slots
        self.provider_mesh: Optional[IProviderMesh] = provider_mesh
        self.tool_system: Optional[IToolSystem] = tool_system
        self.agent_framework: Optional[IAgentFramework] = agent_framework
        self.memory_systems: Optional[IMemorySystems] = memory_systems
        self.workflow_scheduler: Optional[IWorkflowScheduler] = workflow_scheduler
        self.skill_library: Optional[ISkillLibrary] = skill_library
        self.domain_kit: Optional[IDomainKit] = domain_kit
        self.user_profiles: Optional[IUserProfiles] = user_profiles

        # State
        self._initialized = False
        self._created_at = datetime.now()
        self._query_count = 0

    # ═══════════════════════════════════════════════════════════
    # Lifecycle
    # ═══════════════════════════════════════════════════════════

    async def initialize(self) -> None:
        """Initialize all plugged modules.

        Called automatically on first query if not called manually.
        Safe to call multiple times (idempotent).
        """
        if self._initialized:
            return

        # Future phases will call module.initialize() here.
        # Phase 0: just mark as initialized.
        self._initialized = True

    async def shutdown(self) -> None:
        """Gracefully shut down all modules and release resources."""
        # Future phases will call module.shutdown() here.
        self._initialized = False

    # ╂══════════════════════════════════════════════════════════
    # Module Management (Plug-and-Play)
    # ═══════════════════════════════════════════════════════════

    _SLOT_MAP: dict[type, str] = {}  # Populated below via class-level mapping

    def use(self, module: Any) -> str:
        """Plug a module into the harness.

        Automatically detects which slot to use based on the module's type.
        Returns the slot name.

        Raises:
            HarnessError: If the module type is not recognized.

        Example:
            harness.use(ProviderMesh(...))  # -> "provider_mesh"
        """
        slot = self._detect_slot(module)
        if slot is None:
            raise HarnessError(
                code="UNKNOWN_MODULE_TYPE",
                message=(
                    f"Cannot determine module slot for {type(module).__name__}. "
                    f"Expected one of: IProviderMesh, IToolSystem, IAgentFramework, "
                    f"IMemorySystems, IWorkflowScheduler, ISkillLibrary, "
                    f"IDomainKit, IUserProfiles"
                ),
                phase="H0",
            )
        setattr(self, slot, module)
        return slot

    def remove(self, slot_name: str) -> bool:
        """Remove a module by slot name.

        Returns True if a module was removed, False if slot was already empty.
        """
        valid_slots = self._all_slots()
        if slot_name not in valid_slots:
            raise HarnessError(
                code="INVALID_SLOT",
                message=(
                    f"Unknown slot '{slot_name}'. "
                    f"Valid slots: {', '.join(valid_slots)}"
                ),
                phase="H0",
            )
        current = getattr(self, slot_name, None)
        if current is None:
            return False
        setattr(self, slot_name, None)
        return True

    def _detect_slot(self, module: Any) -> Optional[str]:
        """Detect which slot a module belongs to based on its type."""
        # Use isinstance checks against Protocol interfaces.
        # Order matters: check more specific interfaces first.

        if isinstance(module, (IProviderMesh,)):
            return self.SLOT_PROVIDER_MESH
        if isinstance(module, (IToolSystem,)):
            return self.SLOT_TOOL_SYSTEM
        if isinstance(module, (IAgentFramework,)):
            return self.SLOT_AGENT_FRAMEWORK
        if isinstance(module, (IMemorySystems,)):
            return self.SLOT_MEMORY_SYSTEMS
        if isinstance(module, (IWorkflowScheduler,)):
            return self.SLOT_WORKFLOW_SCHEDULER
        if isinstance(module, (ISkillLibrary,)):
            return self.SLOT_SKILL_LIBRARY
        if isinstance(module, (IDomainKit,)):
            return self.SLOT_DOMAIN_KIT
        if isinstance(module, (IUserProfiles,)):
            return self.SLOT_USER_PROFILES

        # Fallback: check for attribute name patterns
        slot_map = {
            "provider_mesh": self.SLOT_PROVIDER_MESH,
            "tool_system": self.SLOT_TOOL_SYSTEM,
            "agent_framework": self.SLOT_AGENT_FRAMEWORK,
            "memory_systems": self.SLOT_MEMORY_SYSTEMS,
            "workflow_scheduler": self.SLOT_WORKFLOW_SCHEDULER,
            "skill_library": self.SLOT_SKILL_LIBRARY,
            "domain_kit": self.SLOT_DOMAIN_KIT,
            "user_profiles": self.SLOT_USER_PROFILES,
        }
        for attr in slot_map:
            if hasattr(module, attr):
                return slot_map[attr]

        return None

    @staticmethod
    def _all_slots() -> list[str]:
        return [
            ModelHarness.SLOT_PROVIDER_MESH,
            ModelHarness.SLOT_TOOL_SYSTEM,
            ModelHarness.SLOT_AGENT_FRAMEWORK,
            ModelHarness.SLOT_MEMORY_SYSTEMS,
            ModelHarness.SLOT_WORKFLOW_SCHEDULER,
            ModelHarness.SLOT_SKILL_LIBRARY,
            ModelHarness.SLOT_DOMAIN_KIT,
            ModelHarness.SLOT_USER_PROFILES,
        ]

    # ═══════════════════════════════════════════════════════════
    # Query (Phase 1+)
    # ═══════════════════════════════════════════════════════════

    async def query(
        self,
        prompt: str,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> QueryResponse:
        """Execute a query against the harness.

        Phase 0: Returns a placeholder indicating no provider mesh is plugged in.
        Phase 1+: Delegates to ProviderMesh for actual model calls.
        """
        self._query_count += 1

        # If a provider mesh is plugged in, delegate to it
        if self.provider_mesh is not None:
            response = await self.provider_mesh.query_complete(
                prompt, model_id=model_id, **kwargs
            )
            return response

        # Phase 0: No provider mesh available
        raise HarnessError(
            code="NO_PROVIDER_MESH",
            message=(
                "No ProviderMesh module is plugged in. "
                "Install Phase 1 (Provider Mesh) and call "
                "harness.use(provider_mesh) to enable queries."
            ),
            phase="H0",
        )

    async def query_stream(
        self,
        prompt: str,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Stream query response chunks.

        Phase 0: Not available. Phase 1+ implements this.
        """
        if self.provider_mesh is not None:
            async for chunk in self.provider_mesh.query(
                prompt, model_id=model_id, **kwargs
            ):
                yield chunk
            return

        raise HarnessError(
            code="NO_PROVIDER_MESH",
            message=(
                "No ProviderMesh module is plugged in. "
                "Install Phase 1 to enable streaming queries."
            ),
            phase="H0",
        )

    # ═══════════════════════════════════════════════════════════
    # Status & Introspection
    # ═══════════════════════════════════════════════════════════

    @property
    def capabilities(self) -> dict[str, Optional[str]]:
        """Return a summary of plugged modules and their types."""
        return {
            "provider_mesh": type(self.provider_mesh).__name__ if self.provider_mesh else None,
            "tool_system": type(self.tool_system).__name__ if self.tool_system else None,
            "agent_framework": type(self.agent_framework).__name__ if self.agent_framework else None,
            "memory_systems": type(self.memory_systems).__name__ if self.memory_systems else None,
            "workflow_scheduler": type(self.workflow_scheduler).__name__ if self.workflow_scheduler else None,
            "skill_library": type(self.skill_library).__name__ if self.skill_library else None,
            "domain_kit": type(self.domain_kit).__name__ if self.domain_kit else None,
            "user_profiles": type(self.user_profiles).__name__ if self.user_profiles else None,
            "initialized": self._initialized,
        }

    def status(self) -> dict[str, Any]:
        """Return a comprehensive status report.

        Useful for health checks, debugging, and the Phase 0 'hello world' test.
        """
        uptime = (datetime.now() - self._created_at).total_seconds()
        return {
            "harness_name": self.config.harness_name,
            "version": "1.0.0",
            "status": "ready" if self._initialized else "not_initialized",
            "uptime_sec": round(uptime, 2),
            "query_count": self._query_count,
            "default_model": self.config.default_model,
            "registered_models": list(self.registry.keys()),
            "model_count": len(self.registry),
            "modules": self.capabilities,
            "data_dir": self.config.data_dir,
        }

    def get_model_config(self, model_id: str) -> ProviderConfig:
        """Look up a model configuration by ID.

        Raises:
            HarnessError: If model_id is not registered.
        """
        cfg = self.registry.get(model_id)
        if cfg is None:
            raise HarnessError(
                code="MODEL_NOT_FOUND",
                message=(
                    f"Model '{model_id}' is not registered. "
                    f"Available: {', '.join(self.registry.keys())}"
                ),
                phase="H0",
            )
        return cfg

    def get_available_models(self) -> list[ProviderConfig]:
        """Return all registered provider configurations."""
        return list(self.registry.values())

    def register_model(self, config: ProviderConfig) -> None:
        """Register an additional model configuration."""
        self.registry[config.model_id] = config

    def __repr__(self) -> str:
        return (
            f"ModelHarness(name={self.config.harness_name!r}, "
            f"models={len(self.registry)}, "
            f"modules_plugged={sum(1 for v in self.capabilities.values() if v and v != 'NoneType')})"
        )
