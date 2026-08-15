"""
Tool Registry — central catalog for all available tools.

Supports:
  - Decorator-based registration (``@registry.register(...)``)
  - Multi-version registration (same name, different semver)
  - Tag-based filtering and discovery
  - OpenAI function-calling format export
  - Fast O(1) lookup
"""

from __future__ import annotations

import inspect
import logging
from collections import defaultdict
from typing import Callable, Optional, Union

from model_harness.core.interfaces import ToolDefinition
from model_harness.tools.dtos import Tool, ToolNotFoundError
from model_harness.tools.schema_gen import generate_tool_spec
from model_harness.tools.versioning import parse_semver

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Central registry for all available tools.

    Tools are stored in a nested dict: ``{name: {version: Tool}}``.
    ``get(name)`` without a version returns the latest semver.
    """

    def __init__(self) -> None:
        # name → {version_str → Tool}
        self._tools: dict[str, dict[str, Tool]] = {}
        # tag → set of tool names
        self._categories: dict[str, set[str]] = defaultdict(set)
        # Schema cache (§3.4 benchmark finding): rebuilding ~52
        # OpenAI-format schemas + the description block per agent run
        # costs ~70ms of CPU per run and serializes on the loop. Both
        # caches are version-keyed; any registration bumps the version.
        self._version: int = 0
        self._openai_cache_key: tuple | None = None
        self._openai_cache: list[dict] = []
        self._desc_cache_version: int = -1
        self._desc_cache: str = ""

    # ──────────────────────────────────────────────────────────────
    # Registration
    # ──────────────────────────────────────────────────────────────

    def register(
        self,
        fn: Optional[Callable] = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        version: str = "1.0.0",
        tags: Optional[list[str]] = None,
        timeout_sec: float = 30.0,
        rate_limit_rpm: int = 0,
        requires_confirmation: bool = False,
        read_only: bool = False,
    ) -> Union[Tool, Callable]:
        """Register a function as a tool. Can be used as a decorator.

        Usage as decorator::

            @registry.register(name="my_tool", tags=["io"])
            def my_tool(x: str) -> str:
                '''Does something.'''
                ...

        Usage direct::

            registry.register(my_func, name="custom")

        Args:
            fn: The function to register (None when used as decorator).
            name: Override function name as tool name.
            description: Override docstring as description.
            version: Semantic version string.
            tags: List of tags for categorization/filtering.
            timeout_sec: Execution timeout.
            rate_limit_rpm: Max calls per minute (0 = unlimited).
            requires_confirmation: If True, requires explicit confirm before exec.
            read_only: If True, the tool has no side effects and is allowed
                in read-only agent modes (EXPLORE, PLAN).

        Returns:
            Tool instance if called directly, or decorator function.
        """
        def _register(func: Callable) -> Tool:
            tool_name = name or func.__name__
            tool_desc = description or inspect.getdoc(func) or f"Execute {tool_name}"
            schema = generate_tool_spec(func, tool_name, tool_desc)
            schema.read_only = read_only

            tool = Tool(
                spec=schema,
                fn=func,
                version=version,
                tags=tags or [],
                timeout_sec=timeout_sec,
                rate_limit_rpm=rate_limit_rpm,
                requires_confirmation=requires_confirmation,
                is_async=inspect.iscoroutinefunction(func),
            )

            # Multi-version storage
            if tool_name not in self._tools:
                self._tools[tool_name] = {}
            self._tools[tool_name][version] = tool
            # Invalidate the schema caches (a registered tool changed
            # the catalog).
            self._version += 1

            # Tag indexing
            for tag in (tags or []):
                self._categories[tag].add(tool_name)

            logger.debug(
                "Registered tool '%s' v%s (tags=%s, async=%s, confirm=%s)",
                tool_name, version, tags or [], tool.is_async,
                requires_confirmation,
            )
            return tool

        if fn is not None:
            return _register(fn)
        return _register

    # ──────────────────────────────────────────────────────────────
    # Lookup
    # ──────────────────────────────────────────────────────────────

    def get(
        self, name: str, version: Optional[str] = None
    ) -> Optional[Tool]:
        """Retrieve a tool by name (and optionally version).

        If no version is given, returns the latest registered version
        (highest semver).

        Args:
            name: Tool name.
            version: Specific version string (e.g. "1.0.0").

        Returns:
            Tool instance or None if not found.
        """
        versions = self._tools.get(name)
        if not versions:
            return None

        if version is not None:
            return versions.get(version)

        # Return latest semver
        latest = max(versions.keys(), key=parse_semver)
        return versions[latest]

    def get_required(
        self, name: str, version: Optional[str] = None
    ) -> Tool:
        """Like get(), but raises ToolNotFoundError if missing."""
        tool = self.get(name, version)
        if tool is None:
            raise ToolNotFoundError(name)
        return tool

    def get_versions(self, name: str) -> list[str]:
        """Return all registered versions for a tool."""
        return list(self._tools.get(name, {}).keys())

    # ───────────────────────────────── get ──────────────────────────────────

    def list_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[ToolDefinition]:
        """List registered tools, optionally filtered by tags (union).

        Args:
            tags: If given, return only tools with at least one matching tag.

        Returns:
            List of ToolDefinition objects.
        """
        if not tags:
            return [
                self.get(name).to_definition()
                for name in self._tools
            ]

        matching_names: set[str] = set()
        for tag in tags:
            matching_names.update(self._categories.get(tag, set()))

        return [
            self.get(name).to_definition()
            for name in matching_names
            if name in self._tools
        ]

    def openai_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[dict]:
        """Return tools in OpenAI function-calling format.

        Cached per (tag-filter, catalog version) — agent runs ask for
        the same list repeatedly; a fresh registration invalidates it.
        Callers get a shallow copy and may append (ask_user) safely.

        Args:
            tags: Optional tag filter.

        Returns:
            List of dicts matching OpenAI tool schema:
            ``[{"type": "function", "function": {...}}]``
        """
        key = (tuple(sorted(tags)) if tags else None, self._version)
        if key != self._openai_cache_key:
            if not tags:
                rebuilt = [
                    self.get(name).spec.to_openai_tool()
                    for name in self._tools
                ]
            else:
                matching_names: set[str] = set()
                for tag in tags:
                    matching_names.update(
                        self._categories.get(tag, set())
                    )
                rebuilt = [
                    self.get(name).spec.to_openai_tool()
                    for name in matching_names
                    if name in self._tools
                ]
            self._openai_cache_key = key
            self._openai_cache = rebuilt
        return list(self._openai_cache)

    def descriptions(self) -> str:
        """The formatted tool-description block for system prompts.

        Version-cached (same rationale as openai_tools). Format is
        byte-identical to the per-run formatting it replaced:
        ``"  - {name}: {description}"`` lines.
        """
        if self._desc_cache_version != self._version:
            lines = []
            for name in self._tools:
                tool = self.get(name)
                if tool is None:
                    continue
                desc = tool.spec.description or ""
                lines.append(f"  - {name}: {desc}")
            self._desc_cache_version = self._version
            self._desc_cache = "\n".join(lines)
        return self._desc_cache

    # ──────────────────────────────────────────────────────────────
    # Introspection
    # ──────────────────────────────────────────────────────────────

    def tool_names(self) -> list[str]:
        """Return all registered tool names."""
        return list(self._tools.keys())

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)
