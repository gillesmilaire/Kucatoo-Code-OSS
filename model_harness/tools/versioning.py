"""
Tool Versioning — semver-based version management for tools.

Supports:
  - Multi-version registration (same tool name, different versions)
  - ``get(name)`` returns the latest (highest semver) version
  - ``get(name, version)`` returns a specific version
  - Migration functions for backward-compatible argument transforms
  - Semantic-version comparison utilities
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Optional

from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

_SEMVER_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a semver string into (major, minor, patch).

    Returns (0, 0, 0) for non-semver strings.
    """
    m = _SEMVER_RE.match(version.strip())
    if not m:
        return (0, 0, 0)
    return (int(m.group("major")), int(m.group("minor")), int(m.group("patch")))


def compare_semver(a: str, b: str) -> int:
    """Compare two semver strings.

    Returns:
        -1 if a < b, 0 if a == b, 1 if a > b.
    """
    ta = parse_semver(a)
    tb = parse_semver(b)
    if ta < tb:
        return -1
    if ta > tb:
        return 1
    return 0


class ToolVersionManager:
    """Manage tool version compatibility and migrations.

    Args:
        registry: The ToolRegistry this manager operates on.
    """

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        # tool_name → {from_version → migration_fn}
        self._migrations: dict[str, dict[str, Callable[[dict], dict]]] = {}

    # ──────────────────────────────────────────────────────────────
    # Migration Registration
    # ──────────────────────────────────────────────────────────────

    def register_migration(
        self,
        tool_name: str,
        from_version: str,
        migration_fn: Callable[[dict], dict],
    ) -> None:
        """Register a migration function for a tool version bump.

        The migration function takes the old arguments dict and returns
        the new arguments dict.

        Args:
            tool_name: Name of the tool.
            from_version: The version being migrated FROM.
            migration_fn: Callable that transforms arguments.
        """
        self._migrations.setdefault(tool_name, {})[from_version] = migration_fn
        logger.debug(
            "Registered migration for '%s' from v%s", tool_name, from_version
        )

    def migrate_arguments(
        self,
        tool_name: str,
        from_version: str,
        arguments: dict,
    ) -> dict:
        """Migrate arguments from an older version to current.

        Args:
            tool_name: Name of the tool.
            from_version: The version the arguments are in.
            arguments: The old arguments dict.

        Returns:
            The migrated arguments dict (or original if no migration registered).
        """
        migrations = self._migrations.get(tool_name, {})
        fn = migrations.get(from_version)
        if fn is not None:
            logger.debug(
                "Migrating '%s' args from v%s", tool_name, from_version
            )
            return fn(arguments)
        return arguments

    # ──────────────────────────────────────────────────────────────
    # Version Queries
    # ──────────────────────────────────────────────────────────────

    def get_latest_version(self, tool_name: str) -> Optional[str]:
        """Return the highest semver registered for ``tool_name``."""
        versions = self.registry.get_versions(tool_name)
        if not versions:
            return None
        return max(versions, key=lambda v: parse_semver(v))

    def is_breaking_change(
        self, old_version: str, new_version: str
    ) -> bool:
        """Check if the version bump is a breaking (major) change."""
        old = parse_semver(old_version)
        new = parse_semver(new_version)
        return new[0] > old[0]
