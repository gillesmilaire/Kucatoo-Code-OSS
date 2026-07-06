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
    SkillResult,
    SkillType,
)
from model_harness.skills.executor import SkillExecutor
from model_harness.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)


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
        For MCP-connected skills, this would connect to the MCP server.

        Args:
            skill_id: The skill to install.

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

        logger.warning("Skill '%s' not found for installation", skill_id)
        return False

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
    ) -> str:
        """Register a custom skill (AC-6.24).

        Custom skills are immediately searchable and usable.

        Args:
            skill: The SkillDefinition to register.
            persist: If True, write to disk.

        Returns:
            Registry key "id@version".
        """
        return self.registry.register(skill, persist=persist)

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
    ) -> SkillResult:
        """Execute a skill by ID.

        This is the main entry point for skill execution.

        Args:
            skill_id: The skill to execute.
            params: Parameters for the skill.
            version: Specific version (optional).
            context: Additional context merged into params.

        Returns:
            SkillResult with output or error.
        """
        return await self.executor.execute(
            skill_id, params, version, context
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
