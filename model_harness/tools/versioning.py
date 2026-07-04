"""
Tool Version Manager — semantic versioning and migration support.

Supports:
  - Semver parsing and comparison
  - Migration registration for version bumps
  - Argument migration from older versions to current
"""

from __future__ import annotations
from typing import Any, Callable, Optional, TYPE_CHECKING
import logging
if TYPE_CHECKING:
    from model_harness.tools.registry import ToolRegistry
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.dtos import Tool

logger = logging.getLogger(__name__)


# ================================================================
# Semver utilities (module-level functions)
# ================================================================

def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string into a (major, minor, patch) tuple.

    Args:
        version: Version string like "1.2.3".

    Returns:
        Tuple of (major, minor, patch) integers.

    Raises:
        ValueError: If the version string is not valid semver.
    """
    parts = version.strip().split(".")
    if len(parts) != 3:
        raise ValueError(
            f"Invalid semver '{version}': expected MAJOR.MINOR.PATCH"
        )
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def compare_semver(v1: str, v2: str) -> int:
    """Compare two semver strings.

    Returns:
        -1 if v1 < v2, 0 if v1 == v2, 1 if v1 > v2
    """
    p1 = parse_semver(v1)
    p2 = parse_semver(v2)
    if p1 < p2:
        return -1
    if p1 > p2:
        return 1
    return 0


# ================================================================
# Version Manager
# ================================================================

class ToolVersionManager:
    """Manage tool version compatibility and migrations.

    Args:
        registry: The ToolRegistry to manage.
    """

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        # tool_name → {from_version → migration_fn}
        self._migrations: dict[str, dict[str, Callable[[dict], dict]]] = {}

    def register_migration(
        self,
        tool_name: str,
        from_version: str,
        migration_fn: Callable[[dict], dict],
    ) -> None:
        """Register a migration function for a tool version bump.

        Args:
            tool_name: The tool to migrate.
            from_version: The version to migrate FROM.
            migration_fn: Function that takes old args dict and returns new args dict.
        """
        if tool_name not in self._migrations:
            self._migrations[tool_name] = {}
        self._migrations[tool_name][from_version] = migration_fn
        logger.debug(
            "Registered migration: %s %s → latest",
            tool_name, from_version,
        )

    def migrate_arguments(
        self,
        tool_name: str,
        from_version: str,
        arguments: dict,
    ) -> dict:
        """Migrate arguments from an older version to current.

        Args:
            tool_name: The tool name.
            from_version: The version the arguments were generated for.
            arguments: The arguments dict to migrate.

        Returns:
            Migrated arguments dict (or original if no migration needed).
        """
        migrations = self._migrations.get(tool_name, {})
        if from_version in migrations:
            logger.debug(
                "Migrating arguments for '%s' from v%s", tool_name, from_version
            )
            return migrations[from_version](arguments)
        return arguments

    def get_version_info(self, tool_name: str) -> dict:
        """Get versioning info for a tool.

        Returns:
            Dict with:
              - ``versions``: list of registered versions
              - ``latest``: latest version string
              - ``has_migrations``: bool
        """
        versions = self.registry.get_versions(tool_name)
        if not versions:
            return {
                "versions": [],
                "latest": None,
                "has_migrations": tool_name in self._migrations,
            }

        latest = max(versions, key=parse_semver)
        return {
            "versions": versions,
            "latest": latest,
            "has_migrations": tool_name in self._migrations,
        }
