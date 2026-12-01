"""
Central orchestrator for Model Harness.

The ModelHarness class is the main entry point for the application.
It composes modules via Protocol-based dependency injection, enabling
plug-and-play architecture.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Optional

from model_harness.core.config import (
    HarnessConfig,
    ProviderConfig,
    is_deprecated,
)
from model_harness.core.interfaces import (
    IProviderMesh,
    IToolSystem,
    IAgentFramework,
    IMemorySystems,
    IWorkflowScheduler,
    ISkillLibrary,
    IDomainKit,
    IUserProfiles,
    HarnessError,
    QueryResponse,
)

logger = logging.getLogger(__name__)


# Module slot names — used for use()/remove()/capabilities
SLOT_NAMES = [
    "provider_mesh",
    "tool_system",
    "agent_framework",
    "memory_systems",
    "workflow_scheduler",
    "skill_library",
    "domain_kit",
    "user_profiles",
]


class ModelHarness:
    """Central orchestrator for Model Harness.

    Composes modules via Protocol-based dependency injection.
    Each module slot can be filled at runtime with use() and removed with remove().

    Example:
        h = ModelHarness()
        await h.initialize()
        print(h.status())
    """

    def __init__(
        self,
        config: Optional[HarnessConfig] = None,
        *,
        provider_mesh: Optional[IProviderMesh] = None,
        tool_system: Optional[IToolSystem] = None,
        agent_framework: Optional[IAgentFramework] = None,
        memory_systems: Optional[IMemorySystems] = None,
        workflow_scheduler: Optional[IWorkflowScheduler] = None,
        skill_library: Optional[ISkillLibrary] = None,
        domain_kit: Optional[IDomainKit] = None,
        user_profiles: Optional[IUserProfiles] = None,
    ):
        self.config = config or HarnessConfig()
        self.registry: dict[str, ProviderConfig] = {}
        self._initialized = False
        self._query_count = 0

        # Module slots
        self.provider_mesh: Optional[IProviderMesh] = provider_mesh
        self.tool_system: Optional[IToolSystem] = tool_system
        self.agent_framework: Optional[IAgentFramework] = agent_framework
        self.memory_systems: Optional[IMemorySystems] = memory_systems
        self.workflow_scheduler: Optional[IWorkflowScheduler] = workflow_scheduler
        self.skill_library: Optional[ISkillLibrary] = skill_library
        self.domain_kit: Optional[IDomainKit] = domain_kit
        self.user_profiles: Optional[IUserProfiles] = user_profiles

        # Register all providers from config
        for provider_cfg in self.config.providers:
            self.registry[provider_cfg.model_id] = provider_cfg
            # Retired/renamed API names resolve to the canonical entry so
            # saved schedules, preferences and sessions keep working.
            for alias in getattr(provider_cfg, "aliases", ()):
                self.registry[alias] = provider_cfg

    # ──────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────

    async def initialize(self) -> None:
        """Initialize the harness and all registered modules.

        Every plugged-in module that exposes an ``initialize()`` hook
        (sync or async — e.g. ``MemorySystems.initialize``) is invoked.
        Modules without a hook are skipped, so lazy-init paths keep
        working exactly as before. A module that fails to initialize is
        logged and skipped rather than aborting the whole harness.

        Idempotent — safe to call multiple times; module hooks run once.
        """
        if self._initialized:
            return
        self._initialized = True

        for slot in SLOT_NAMES:
            module = getattr(self, slot, None)
            if module is None:
                continue
            hook = getattr(module, "initialize", None)
            if not callable(hook):
                continue
            try:
                result = hook()
                if inspect.isawaitable(result):
                    await result
                logger.debug("Initialized module in slot '%s'", slot)
            except Exception as e:
                logger.warning(
                    "Module in slot '%s' failed to initialize: %s",
                    slot, e,
                )

    async def shutdown(self) -> None:
        """Shut down the harness, releasing all resources."""
        self._initialized = False

    # ──────────────────────────────────────────────────────────
    # Model Registry
    # ──────────────────────────────────────────────────────────

    def get_model_config(self, model_id: str) -> ProviderConfig:
        """Get the configuration for a specific model.

        Raises:
            HarnessError: If the model_id is not registered.
        """
        if model_id not in self.registry:
            raise HarnessError(
                code="MODEL_NOT_FOUND",
                message=f"Model '{model_id}' is not registered. "
                        f"Available: {list(self.registry.keys())}",
                phase="H0",
            )
        return self.registry[model_id]

    def register_model(self, config: ProviderConfig) -> None:
        """Register a new model/provider configuration."""
        self.registry[config.model_id] = config
        for alias in getattr(config, "aliases", ()):
            self.registry[alias] = config

    def list_models(self) -> list[str]:
        """Return the canonical registered model IDs.

        Alias keys (retired API names) resolve in the registry but are
        deliberately excluded here — they must not reach the model
        picker or the router's candidate list.
        """
        aliases = {
            alias
            for cfg in self.config.providers
            for alias in getattr(cfg, "aliases", ())
        }
        return [m for m in self.registry if m not in aliases]

    # ──────────────────────────────────────────────────────────
    # Module Management (Plug-and-Play)
    # ──────────────────────────────────────────────────────────

    # Mapping from Protocol type to slot name
    _PROTOCOL_MAP: dict[type, str] = {
        IProviderMesh: "provider_mesh",
        IToolSystem: "tool_system",
        IAgentFramework: "agent_framework",
        IMemorySystems: "memory_systems",
        IWorkflowScheduler: "workflow_scheduler",
        ISkillLibrary: "skill_library",
        IDomainKit: "domain_kit",
        IUserProfiles: "user_profiles",
    }

    def use(self, module: Any) -> bool:
        """Plug a module into the harness.

        The slot is auto-detected based on the module's type. The module
        must implement one of the I* Protocol interfaces.

        Args:
            module: The module instance to plug in.

        Returns:
            True once the module is plugged into its slot.

        Raises:
            HarnessError: If the module type is not recognized.
        """
        if module is None:
            raise HarnessError(
                code="INVALID_MODULE",
                message="Cannot plug in None",
                phase="H0",
            )

        # Detect which slot this module belongs to
        slot_name = None
        for proto, name in self._PROTOCOL_MAP.items():
            if isinstance(module, proto):
                slot_name = name
                break

        if slot_name is None:
            # Fallback: check by duck-typing on method names
            slot_name = self._detect_slot_by_methods(module)

        if slot_name is None:
            raise HarnessError(
                code="UNKNOWN_MODULE_TYPE",
                message=f"Cannot determine module slot for type "
                        f"'{type(module).__name__}'. Module must implement "
                        f"one of the Protocol interfaces.",
                phase="H0",
            )

        setattr(self, slot_name, module)
        return True

    def remove(self, slot_name: str) -> bool:
        """Remove a module from a slot.

        Args:
            slot_name: The slot to remove from (e.g. 'provider_mesh').

        Returns:
            True if a module was removed, False if the slot was already empty.

        Raises:
            HarnessError: If the slot name is not valid.
        """
        if slot_name not in SLOT_NAMES:
            raise HarnessError(
                code="INVALID_SLOT",
                message=f"'{slot_name}' is not a valid module slot. "
                        f"Valid slots: {SLOT_NAMES}",
                phase="H0",
            )

        current = getattr(self, slot_name, None)
        if current is None:
            return False
        setattr(self, slot_name, None)
        return True

    def _detect_slot_by_methods(self, module: Any) -> Optional[str]:
        """Detect slot by duck-typing on method names."""
        module_methods = set(dir(module))
        method_signatures = {
            "provider_mesh": {"query", "query_complete", "get_available_models"},
            "tool_system": {"register_tool", "list_tools", "execute_tool"},
            "agent_framework": {"run"},
            "memory_systems": {"stm_write", "stm_read", "mtm_set", "mtm_get"},
            "workflow_scheduler": {"execute", "schedule", "cancel"},
            "skill_library": {"list_skills", "install_skill"},
            "domain_kit": {"list_domains", "detect_domain"},
            "user_profiles": {"create_profile", "get_profile", "record_interaction"},
        }
        for slot, required_methods in method_signatures.items():
            if required_methods.issubset(module_methods):
                return slot
        return None

    # ──────────────────────────────────────────────────────────
    # Status & Introspection
    # ──────────────────────────────────────────────────────────

    @property
    def capabilities(self) -> dict[str, Optional[str]]:
        """Return a dict of slot_name -> module_type_name (or None)."""
        caps = {}
        for slot in SLOT_NAMES:
            mod = getattr(self, slot, None)
            if mod is not None:
                caps[slot] = type(mod).__name__
            else:
                caps[slot] = None
        caps["initialized"] = self._initialized
        return caps

    def status(self) -> dict[str, Any]:
        """Return the current status of the harness.

        ``registered_models`` lists the models we actually serve today: the
        canonical ids, minus anything tagged legacy. The raw registry also
        holds *retired names* (``ProviderConfig.aliases``, e.g. the pre-V4.1
        DeepSeek flash names) which must keep resolving for old schedules but
        must never be advertised as current — they are reported separately as
        ``model_aliases``. Legacy entries that are still addressable are
        reported as ``deprecated_models`` rather than silently mixed in.
        """
        canonical = self.list_models()
        alias_keys = sorted(set(self.registry) - set(canonical))
        deprecated = [
            model_id for model_id in canonical
            if is_deprecated(self.registry[model_id])
        ]
        current = [m for m in canonical if m not in deprecated]
        return {
            "version": "1.0.0",
            "status": "ready" if self._initialized else "not_initialized",
            "harness_name": self.config.harness_name,
            "query_count": self._query_count,
            "registered_models": current,
            "model_count": len(current),
            "deprecated_models": deprecated,
            "model_aliases": alias_keys,
            "default_model": self.config.default_model,
            "capabilities": self.capabilities,
        }

    # ──────────────────────────────────────────────────────────
    # Query Interface (requires provider_mesh or agent_framework)
    # ──────────────────────────────────────────────────────────

    async def query(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        use_agent: bool = False,
        tools: Optional[list[str]] = None,
        agent_max_steps: int = 15,
    ) -> QueryResponse:
        """Execute a query against the harness.

        If use_agent=True and an agent framework is plugged in, routes through
        the agent for multi-step reasoning. Otherwise, uses the provider mesh
        for a direct model call.

        Raises:
            HarnessError: If no provider mesh or agent framework is available.
        """
        self._query_count += 1

        if use_agent and self.agent_framework is not None:
            result = await self.agent_framework.run(
                prompt,
                model_id=model_id,
                tools=tools,
                max_steps=agent_max_steps,
            )
            return result

        if self.provider_mesh is None:
            raise HarnessError(
                code="NO_PROVIDER_MESH",
                message="No provider mesh is plugged in. "
                        "Call harness.use(provider_mesh) to add one.",
                phase="H0",
            )

        return await self.provider_mesh.query_complete(
            prompt,
            model_id=model_id or self.config.default_model,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    async def query_stream(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        """Stream query response chunks (requires provider_mesh).

        Yields text chunks from the model as they arrive.
        """
        if self.provider_mesh is None:
            raise HarnessError(
                code="NO_PROVIDER_MESH",
                message="No provider mesh is plugged in.",
                phase="H0",
            )
        async for chunk in self.provider_mesh.query(
            prompt,
            model_id=model_id or self.config.default_model,
            **kwargs,
        ):
            yield chunk

    # ──────────────────────────────────────────────────────────
    # Dunder Methods
    # ──────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        return (
            f"ModelHarness(name={self.config.harness_name!r}, "
            f"models={len(self.registry)}, "
            f"status={'ready' if self._initialized else 'not_initialized'})"
        )
