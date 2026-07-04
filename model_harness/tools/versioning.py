"""
Tool Version Manager — semantic versioning and migration support.

Supports:
  - Semver parsing and comparison
  - Migration registration for version bumps
  - Argument migration from older versions to current
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


# ================================================================
# Semver utilities
# ================================================================

_SEMVER_RE = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:[-+].*)?$"
)


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string into a comparable tuple.

    Args:
        version: Version string like ``"1.2.3"`` or ``"v2.0.0"``.
            Pre-release/build suffixes (e.g. ``"1.0.0-rc1"``) are
            stripped — only the numeric core is used for comparison.

    Returns:
        ``(major, minor, patch)`` integer tuple.

    Raises:
        ValueError: If *version* is not a valid semver string.
    """
    match = _SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Invalid semver: '{version}'")
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )


def compare_semver(a: str, b: str) -> int:
    """Compare two semantic version strings.

    Args:
        a: First version string.
        b: Second version string.

    Returns:
        - ``-1`` if *a* < *b*
        -  ``0`` if *a* == *b*
        -  ``1`` if *a* > *b*
    """
    ta = parse_semver(a)
    tb = parse_semver(b)
    if ta < tb:
        return -1
    if ta > tb:
        return 1
    return 0


# ================================================================
# Version Manager
# ================================================================

class ToolVersionManager:
    """Manage tool version compatibility and migrations.

    Args:
        registry: The :class:`ToolRegistry` to operate on.
    """

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        # tool_name → {from_version → migration_fn}
        self._migrations: dict[
            str, dict[str, Callable[[dict], dict]]
        ] = {}

    def register_migration(
        self,
        tool_name: str,
        from_version: str,
        migration_fn: Callable[[dict], dict],
    ) -> None:
        """Register a migration function for a tool version bump.

        When a caller invokes :meth:`migrate_arguments` with a
        ``from_version`` that matches a registered migration, the
        migration function is called to transform old-style arguments
        into the format expected by the current (latest) version.

        Args:
            tool_name: Name of the tool.
            from_version: The version being migrated *from*.
            migration_fn: Callable that receives the old argument
                dict and returns a new argument dict.
        """
        if tool_name not in self._migrations:
            self._migrations[tool_name] = {}
        self._migrations[tool_name][from_version] = migration_fn
        logger.debug(
            "Registered migration for '%s' from v%s",
            tool_name, from_version,
        )

    def migrate_arguments(
        self,
        tool_name: str,
        from_version: str,
        arguments: dict,
    ) -> dict:
        """Migrate arguments from an older version to the current one.

        If no migration is registered for the given ``from_version``,
        the arguments are returned unchanged.

        Args:
            tool_name: Name of the tool.
            from_version: Version the arguments originate from.
            arguments: The argument dict to migrate.

        Returns:
            A (possibly transformed) argument dict.
        """
        migrations = self._migrations.get(tool_name, {})
        if from_version in migrations:
            migrated = migrations[from_version](dict(arguments))
            logger.debug(
                "Migrated '%s' args from v%s: %s → %s",
                tool_name, from_version, arguments, migrated,
            )
            return migrated
        return arguments

    def get_latest_version(self, tool_name: str) -> str | None:
        """Return the highest semver string for a tool, or ``None``."""
        versions = self.registry.get_versions(tool_name)
        if not versions:
            return None
        return max(versions, key=parse_semver)

    def needs_migration(
        self, tool_name: str, current_version: str
    ) -> bool:
        """Check whether *current_version* is behind the latest registered.

        Args:
            tool_name: Tool name to check.
            current_version: The version currently in use.

        Returns:
            ``True`` if a newer version exists.
        """
        latest = self.get_latest_version(tool_name)
        if latest is None:
            return False
        return compare_semver(current_version, latest) < 0
