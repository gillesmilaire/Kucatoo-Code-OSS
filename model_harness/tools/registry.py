"""
Tool Registry — central catalog of registered tools.

Supports decorator-based registration, tag-based filtering,
OpenAI-format export, and versioned lookups.
"""

from __future__ import annotations

import inspect
import logging
from collections import defaultdict
from typing import Any, Callable, Optional

from model_harness.core.interfaces import ToolDefinition
from model_harness.tools.dtos import Tool, ToolSpec, ToolNotFoundError
from model_harness.tools.schema_gen import generate_tool_spec

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Central registry for all available tools.

    Tools are keyed by ``name``. Versioned tools use ``name@version``
    as an alternative lookup key. Calling ``get(name)`` without a version
    returns the highest semver registered for that name.

    Example::

        registry = ToolRegistry()

        @registry.register(name="add", tags=["math"])
        def add(a: int, b: int) -> int:
            '''Add two numbers.'''
            return a + b
    """

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}                  # name → latest
        self._versioned: dict[str, dict[str, Tool]] = {}   # name → {version → Tool}
        self._categories: dict[str, list[str]] = defaultdict(list)

    # ──────────────────────────────────────────────────────────────
    # Registration
    # ──────────────────────────────────────────────────────────────

    def register(
        self,
        func: Optional[Callable] = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        version: str = "1.0.0",
        tags: Optional[list[str]] = None,
        author: str = "system",
        timeout_sec: float = 30.0,
        rate_limit_rpm: int = 0,
        requires_confirmation: bool = False,
    ) -> Any:
        """Register a function as an AI-callable tool.

        Can be used as a bare decorator, a decorator with arguments,
        or called directly with a function.

        Args:
            func: The function to register (when used as bare decorator).
            name: Override the tool name (defaults to func.__name__).
            description: Override description (defaults to docstring).
            version: Semantic version string.
            tags: Optional list of category tags.
            author: Author/owner of this tool.
            timeout_sec: Maximum execution time.
            rate_limit_rpm: Rate limit in requests-per-minute (0 = unlimited).
            requires_confirmation: If True, tool pauses for confirmation.

        Returns:
            The Tool object (when called with a function directly),
            or a decorator (when called with keyword arguments only).
        """

        def _do_register(fn: Callable) -> Tool:
            tool_name = name or fn.__name__
            tool_desc = description or (fn.__doc__ or "").strip().splitlines()[0] \
                if fn.__doc__ else f"Execute {tool_name}"
            # Fallback if docstring is just whitespace
            if not tool_desc:
                tool_desc = f"Execute {tool_name}"

            spec = generate_tool_spec(fn, tool_name, tool_desc)

            tool = Tool(
                spec=spec,
                fn=fn,
                version=version,
                tags=list(tags or []),
                author=author,
                timeout_sec=timeout_sec,
                rate_limit_rpm=rate_limit_rpm,
                requires_confirmation=requires_confirmation,
                is_async=inspect.iscoroutinefunction(fn),
            )

            self._tools[tool_name] = tool
            self._versioned.setdefault(tool_name, {})[version] = tool

            for tag in (tags or []):
                if tool_name not in self._categories[tag]:
                    self._categories[tag].append(tool_name)

            logger.debug("Registered tool '%s' v%s", tool_name, version)
            return tool

        if func is not None:
            return _do_register(func)
        return _do_register

    # ──────────────────────────────────────────────────────────────
    # Lookup
    # ──────────────────────────────────────────────────────────────

    def get(self, name: str, version: Optional[str] = None) -> Optional[Tool]:
        """Look up a tool by name, optionally by version.

        Args:
            name: Tool name.
            version: Semantic version string. If None, returns the
                     latest registered version (highest semver).

        Returns:
            The Tool, or None if not found.
        """
        if version is not None:
            return self._versioned.get(name, {}).get(version)
        return self._tools.get(name)

    def get_required(self, name: str, version: Optional[str] = None) -> Tool:
        """Like ``get()`` but raises ToolNotFoundError if missing."""
        tool = self.get(name, version)
        if tool is None:
            raise ToolNotFoundError(name)
        return tool

    def get_versions(self, name: str) -> list[str]:
        """Return all registered versions for a tool name."""
        return list(self._versioned.get(name, {}).keys())

    # ──────────────────────────────────────────────────────────────
    # Listing
    # ──────────────────────────────────────────────────────────────

    def list_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[ToolDefinition]:
        """List all registered tools as ToolDefinition DTOs.

        Args:
            tags: If provided, only return tools with at least one
                  matching tag.
        """
        if not tags:
            return [t.to_definition() for t in self._tools.values()]

        seen: set[str] = set()
        result: list[ToolDefinition] = []
        for tag in tags:
            for tname in self._categories.get(tag, []):
                if tname in seen:
                    continue
                seen.add(tname)
                tool = self._tools.get(tname)
                if tool:
                    result.append(tool.to_definition())
        return result

    def list_specs(self, tags: Optional[list[str]] = None) -> list[ToolSpec]:
        """List all ToolSpec objects (internal, richer than ToolDefinition)."""
        if not tags:
            return [t.spec for t in self._tools.values()]
        seen: set[str] = set()
        result: list[ToolSpec] = []
        for tag in tags:
            for tname in self._categories.get(tag, []):
                if tname in seen:
                    continue
                seen.add(tname)
                tool = self._tools.get(tname)
                if tool:
                    result.append(tool.spec)
        return result

    def openai_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        """Return tools in OpenAI function-calling format."""
        return [s.to_openai_tool() for s in self.list_specs(tags)]

    # ──────────────────────────────────────────────────────────────
    # Utilities
    # ──────────────────────────────────────────────────────────────

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def tool_names(self) -> list[str]:
        """Return all registered tool names."""
        return list(self._tools.keys())

    def unregister(self, name: str) -> bool:
        """Remove a tool from the registry.

        Returns:
            True if the tool was removed, False if it wasn't registered.
        """
        if name not in self._tools:
            return False
        tool = self._tools.pop(name)
        for tag in tool.tags:
            if name in self._categories.get(tag, []):
                self._categories[tag].remove(name)
        self._versioned.pop(name, None)
        return True
