"""
Skill Library — Phase 6 facade implementing ISkillLibrary.

This is the public-facing interface that plugs into ModelHarness
via ``harness.use(SkillLibrary())``.

It composes:
  - SkillRegistry (registration, persistence, search, versioning)
  - SkillExecutor (execution of all four skill types)
  - Built-in catalog (code_review, summarizer, translator, etc.)

Usage::

    from model_harness.skills import SkillLibrary

    lib = SkillLibrary(
        harness=harness,
        tool_system=ts,
        agent_framework=af,
        memory_manager=mm,
    )
    harness.use(lib)

    # Search for skills
    results = lib.search("code review")

    # Execute a skill
    result = await lib.execute_skill("code_review", {"filepath": "app.py"})

    # Register a custom skill
    lib.register_skill(my_skill_def)
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.core.interfaces import ISkillLibrary
from model_harness.skills.catalog import register_builtin_skills
from model_harness.skills.dtos import (
    SkillDefinition,
    SkillParameter,
    SkillResult,
    SkillType,
)
from model_harness.skills.executor import SkillExecutor
from model_harness.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)

# JSON Schema type -> SkillParameter type for MCP tool parameters.
_JSON_TYPE_TO_SKILL = {
    "string": "string",
    "integer": "integer",
    "boolean": "boolean",
}


class SkillLibrary(ISkillLibrary):
    """Phase 6 Skill Library facade.

    Implements the ISkillLibrary protocol, composing the registry
    and executor into a single interface that plugs into ModelHarness.

    Args:
        harness: ModelHarness instance (for dependency injection).
        tool_system: Phase 2 ToolSystem (for TOOL skills).
        agent_framework: Phase 3 AgentFramework (for AGENT skills).
        memory_manager: Phase 4 MemoryManager (for MEMORY skills).
        storage_path: Directory for YAML skill persistence.
        load_builtins: If True, register built-in skills on init.
        max_depth: Maximum composition depth (AC-6.11).
    """

    def __init__(
        self,
        harness: Any = None,
        tool_system: Any = None,
        agent_framework: Any = None,
        memory_manager: Any = None,
        storage_path: str = "skills",
        load_builtins: bool = True,
        max_depth: int = 5,
    ) -> None:
        self.harness = harness
        self.registry = SkillRegistry(storage_path=storage_path)
        self.executor = SkillExecutor(
            registry=self.registry,
            harness=harness,
            tool_system=tool_system,
            agent_framework=agent_framework,
            memory_manager=memory_manager,
            max_depth=max_depth,
        )

        # MCP clients connected via install_skills_from_mcp (server
        # name -> MCPClient), closed via close_mcp_clients().
        self._mcp_clients: dict[str, Any] = {}

        # Try to load existing YAML skills from disk
        loaded = self.registry.load_catalog()
        if loaded:
            logger.info("Loaded %d skills from %s", loaded, storage_path)

        # Register built-in catalog
        if load_builtins:
            register_builtin_skills(self.registry, persist=False)

        logger.info(
            "SkillLibrary initialized: %d skills, %d versions",
            self.registry.count(), self.registry.total_versions(),
        )

    # ------------------------------------------------------------------ #
    # ISkillLibrary Protocol Implementation
    # ------------------------------------------------------------------ #

    def list_skills(self) -> list[dict]:
        """List all available skills (ISkillLibrary protocol).

        Returns:
            List of skill definition dicts.
        """
        return self.registry.list_installed()

    async def install_skill(self, skill_id: str) -> bool:
        """Install a skill from the catalog (ISkillLibrary protocol).

        For built-in skills, this is a no-op (already registered).
        For MCP-connected skills (opt-in), pass ``"mcp:<server-name>"``
        to install every tool from that configured MCP satellite server
        as a TOOL skill (see install_skills_from_mcp).

        Args:
            skill_id: The skill to install, or ``"mcp:<server-name>"``.

        Returns:
            True if the skill is now available.
        """
        skill = self.registry.get(skill_id)
        if skill:
            logger.info("Skill '%s' already installed", skill_id)
            return True

        # Try loading from disk
        loaded = self.registry.load_catalog()
        if loaded:
            skill = self.registry.get(skill_id)
            if skill:
                logger.info("Installed skill '%s' from disk", skill_id)
                return True

        # MCP satellite install (MCP-Arc.md H6, opt-in, fail-open).
        if skill_id.startswith("mcp:"):
            server_name = skill_id[4:]
            installed = await self.install_skills_from_mcp(server_name)
            if installed:
                logger.info(
                    "Installed %d skill(s) from MCP server '%s'",
                    len(installed), server_name,
                )
                return True
            return False

        logger.warning("Skill '%s' not found for installation", skill_id)
        return False

    async def install_skills_from_mcp(
        self,
        server: Any,
        *,
        tool_system: Any = None,
        persist: bool = False,
    ) -> list[str]:
        """Install skills from an MCP satellite server's tools (H6).

        Bridges the server's tools into the Phase 2 tool registry (via
        model_harness.mcp.bridge) and wraps each one as a TOOL skill
        named ``mcp_{server}__{tool}``. Opt-in and fail-open: any
        connection failure logs a warning and returns [].

        Args:
            server: MCP server config (from core.config), a server name
                resolved against ``harness.config.mcp_servers``, or an
                already-connected MCPClient (bridged into the registry;
                the caller keeps ownership of the client lifecycle).
            tool_system: Phase 2 ToolSystem whose registry receives the
                proxied tools. Defaults to the one injected at
                construction.
            persist: If True, persist the new skills to disk.

        Returns:
            List of installed skill IDs ([] on any failure).
        """
        ts = tool_system or self.executor.tool_system
        if ts is None:
            logger.warning(
                "MCP skill install '%s': no tool system available", server,
            )
            return []

        from model_harness.mcp.bridge import (
            connect_and_register,
            register_client_tools,
        )
        from model_harness.mcp.client import MCPClient

        if isinstance(server, str):
            config = self._find_mcp_server_config(server)
            if config is None:
                logger.warning(
                    "MCP skill install: no config found for server '%s'",
                    server,
                )
                return []
            server = config

        try:
            if isinstance(server, MCPClient):
                tools = await server.list_tools()
                server_name = server.name
                registered = register_client_tools(ts.registry, server, tools)
            else:
                result = await connect_and_register(ts.registry, server)
                if not result.connected:
                    return []
                server_name = result.server_name
                registered = result.tools_registered
                tools = result.tools
                if result.client is not None:
                    self._mcp_clients[server_name] = result.client
        except Exception as exc:
            logger.warning(
                "MCP skill install from '%s' failed (fail-open): %s",
                server, exc,
            )
            return []

        installed: list[str] = []
        for mcp_tool, registered_name in zip(tools, registered):
            skill_id = f"mcp_{registered_name}"
            skill = SkillDefinition(
                id=skill_id,
                name=mcp_tool.name,
                description=(
                    mcp_tool.description
                    or f"MCP tool '{mcp_tool.name}' from server '{server_name}'"
                ),
                skill_type=SkillType.TOOL,
                author=f"mcp:{server_name}",
                tags=["mcp", f"mcp:{server_name}"],
                parameters=_skill_params_from_mcp_tool(mcp_tool),
                tool_name=registered_name,
            )
            self.registry.register(skill, persist=persist)
            installed.append(skill_id)

        logger.info(
            "Installed %d MCP skill(s) from server '%s'",
            len(installed), server_name,
        )
        return installed

    def _find_mcp_server_config(self, name: str) -> Any:
        """Look up an MCP server config by name in the harness config."""
        config = getattr(self.harness, "config", None)
        for server in getattr(config, "mcp_servers", None) or []:
            if getattr(server, "name", None) == name:
                return server
        return None

    async def close_mcp_clients(self) -> None:
        """Shut down MCP clients connected via install_skills_from_mcp.

        Never raises. Clients passed in already-connected remain the
        caller's responsibility and are not tracked here.
        """
        for name, client in list(self._mcp_clients.items()):
            try:
                await client.close()
            except Exception as exc:
                logger.debug("MCP client '%s' close error: %s", name, exc)
        self._mcp_clients.clear()

    async def uninstall_skill(self, skill_id: str) -> bool:
        """Uninstall a skill (ISkillLibrary protocol).

        Args:
            skill_id: The skill to uninstall.

        Returns:
            True if the skill was removed.
        """
        return self.registry.deregister(skill_id)

    # ------------------------------------------------------------------ #
    # Extended API (beyond ISkillLibrary protocol)
    # ------------------------------------------------------------------ #

    def register_skill(
        self,
        skill: SkillDefinition,
        *,
        persist: bool = True,
        admission: str = "committed",
    ) -> str:
        """Register a custom skill (AC-6.24).

        Custom skills are immediately searchable and usable.

        Args:
            skill: The SkillDefinition to register.
            persist: If True, write to disk.
            admission: Verification-gated admission status. "committed"
                (default) is immediately resolvable/executable; "candidate"
                is registered but invisible to get/search/list/execute
                until ``commit_skill``. Call-site policy: explicit user
                registrations (and the built-in catalog, which registers
                with persist=False) stay committed; only automated or
                run-mined skill candidates should pass "candidate".

        Returns:
            Registry key "id@version".
        """
        return self.registry.register(skill, persist=persist, admission=admission)

    def commit_skill(
        self,
        skill_id: str,
        version: Optional[str] = None,
        *,
        reviewer: str = "",
        production_proof: Any = None,
        provenance_hook: Any = None,
    ) -> bool:
        """Promote a reviewed candidate; production needs separate proof."""
        return self.registry.commit(
            skill_id,
            version,
            reviewer=reviewer,
            production_proof=production_proof,
            provenance_hook=provenance_hook,
        )

    def list_candidate_skills(self) -> list[SkillDefinition]:
        """List all candidate (uncommitted) skill versions — admin view."""
        return self.registry.list_candidates()

    def search(
        self,
        query: str = "",
        tags: Optional[list[str]] = None,
        skill_type: Optional[SkillType] = None,
        limit: int = 10,
    ) -> list[SkillDefinition]:
        """Search skills by text, tags, and/or type.

        Args:
            query: Text to search in name, description, and tags.
            tags: Filter by tags (must match at least one).
            skill_type: Filter by skill type.
            limit: Maximum results.

        Returns:
            List of SkillDefinition sorted by relevance.
        """
        return self.registry.search(
            query=query, tags=tags, skill_type=skill_type, limit=limit
        )

    def get_skill(
        self,
        skill_id: str,
        version: Optional[str] = None,
    ) -> Optional[SkillDefinition]:
        """Get a skill definition by ID."""
        return self.registry.get(skill_id, version)

    async def execute_skill(
        self,
        skill_id: str,
        params: Optional[dict] = None,
        version: Optional[str] = None,
        context: Optional[dict] = None,
        policy: Any = None,
    ) -> SkillResult:
        """Execute a skill by ID under an optional trusted caller policy.

        Args:
            skill_id: The skill to execute.
            params: Parameters for the skill.
            version: Specific version (optional).
            context: Additional template context merged into params.
            policy: Server/parent-derived SkillExecutionPolicy. Skill params
                and context cannot supply or replace this authority.

        Returns:
            SkillResult with output or error.
        """
        return await self.executor.execute(
            skill_id, params, version, context, policy=policy
        )

    def list_by_tag(self, tag: str) -> list[SkillDefinition]:
        """List all skills with a specific tag."""
        return self.registry.list_by_tag(tag)

    def deprecate_skill(self, skill_id: str, version: str) -> bool:
        """Mark a skill version as deprecated (AC-6.14)."""
        return self.registry.deprecate(skill_id, version)

    def rollback_skill(self, skill_id: str) -> Optional[str]:
        """Rollback to the previous version of a skill (AC-6.15).

        Returns:
            The now-active version, or None if no rollback possible.
        """
        return self.registry.rollback(skill_id)

    def get_dependencies(self, skill_id: str) -> list[str]:
        """Get all transitive dependencies of a skill."""
        return self.registry.get_dependencies(skill_id)

    def verify_skill_signature(self, skill: SkillDefinition) -> bool:
        """Verify a code-signed skill (AC-6.18)."""
        return self.registry.verify_signature(skill)

    @property
    def capabilities(self) -> dict[str, Any]:
        """Return capability info for the harness status."""
        return {
            "total_skills": self.registry.count(),
            "total_versions": self.registry.total_versions(),
            "has_tool_system": self.executor.tool_system is not None,
            "has_agent_framework": self.executor.agent_framework is not None,
            "has_memory_manager": self.executor.memory is not None,
        }

    def __repr__(self) -> str:
        return (
            f"SkillLibrary(skills={self.registry.count()}, "
            f"versions={self.registry.total_versions()})"
        )


def _skill_params_from_mcp_tool(mcp_tool: Any) -> list[SkillParameter]:
    """Map an MCP tool's inputSchema to SkillParameter entries."""
    schema = getattr(mcp_tool, "input_schema", None) or {}
    properties = schema.get("properties")
    required = schema.get("required")
    required_set = set(required) if isinstance(required, list) else set()
    params: list[SkillParameter] = []
    for pname, pspec in (properties or {}).items():
        pspec = pspec if isinstance(pspec, dict) else {}
        params.append(SkillParameter(
            name=str(pname),
            type=_JSON_TYPE_TO_SKILL.get(pspec.get("type"), "string"),
            description=str(pspec.get("description", "") or ""),
            required=pname in required_set,
            default=pspec.get("default"),
        ))
    return params
