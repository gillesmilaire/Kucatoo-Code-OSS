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
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:
    from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────
# Semver utilities
# ─────────────────────────────────────────────────────────────────────

_SEMVER_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:[-](?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string into (major, minor, patch).

    Raises:
        ValueError: If *version* is not valid semver.
    """
    match = _SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Invalid semver: {version!r}")
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )


def compare_semver(a: str, b: str) -> int:
    """Compare two semver strings.

    Returns:
        -1 if *a* < *b*, 0 if equal, 1 if *a* > *b*.
    """
    pa, pb = parse_semver(a), parse_semver(b)
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def latest_semver(versions: list[str]) -> str:
    """Return the highest semver from a list."""
    if not versions:
        raise ValueError("No versions provided")
    sorted_versions = sorted(versions, key=lambda v: parse_semver(v))
    return sorted_versions[-1]


# ─────────────────────────────────────────────────────────────────────
# ToolVersionManager
# ─────────────────────────────────────────────────────────────────────


class ToolVersionManager:
    """Manage tool version compatibility.

    Each tool can have multiple versions registered in the ToolRegistry.
    The version manager tracks migrations between versions so that
    arguments from older versions can be automatically upgraded.
    """

    def __init__(self, registry: "ToolRegistry") -> None:
        self.registry = registry
        # tool_name → {from_version → migration_fn}
        self._migrations: dict[str, dict[str, Callable[[dict], dict]]] = {}

    # ── Migration registration ─────────────────────────────────────

    def register_migration(
        self,
        tool_name: str,
        from_version: str,
        migration_fn: Callable[[dict], dict],
    ) -> None:
        """Register a migration function for a tool version bump.

        When ``migrate_arguments`` is called with ``from_version``, the
        registered ``migration_fn`` will transform old arguments into
        the new format.

        Args:
            tool_name: Name of the tool.
            from_version: The old version string (e.g. ``"1.0.0"``).
            migration_fn: Callable that receives a dict of old arguments
                and returns a dict of new arguments.
        """
        if tool_name not in self._migrations:
            self._migrations[tool_name] = {}
        self._migrations[tool_name][from_version] = migration_fn
        logger.debug(
            "Migration registered for %s from %s", tool_name, from_version
        )

    # ── Migration execution ────────────────────────────────────────

    def migrate_arguments(
        self,
        tool_name: str,
        from_version: str,
        arguments: dict,
    ) -> dict:
        """Migrate arguments from an older version to current.

        If no migration is registered for the given ``from_version``,
        arguments are returned unchanged.

        Args:
            tool_name: Name of the tool.
            from_version: Version the arguments originate from.
            arguments: Original arguments dict.

        Returns:
            Migrated arguments dict (may be the same object if no
            migration needed).
        """
        migrations = self._migrations.get(tool_name, {})
        if from_version in migrations:
            migrated = migrations[from_version](arguments)
            logger.debug(
                "Migrated %s args from %s → %s",
                tool_name,
                from_version,
                migrated,
            )
            return migrated
        return arguments

    # ── Version helpers ────────────────────────────────────────────

    def get_latest_version(self, tool_name: str) -> Optional[str]:
        """Return the latest registered version for a tool.

        Delegates to the registry's version tracking. If the tool
        only has a single version, that version is returned.
        """
        versions = self.registry.get_versions(tool_name)
        if not versions:
            return None
        return latest_semver(versions)

    def is_breaking_change(
        self, old_version: str, new_version: str
    ) -> bool:
        """Check if a version bump is a breaking change (major bump)."""
        old_parts = parse_semver(old_version)
        new_parts = parse_semver(new_version)
        return new_parts[0] != old_parts[0]

    def is_minor_change(
        self, old_version: str, new_version: str
    ) -> bool:
        """Check if a version bump is a minor change (minor bump only)."""
        old_parts = parse_semver(old_version)
        new_parts = parse_semver(new_version)
        return (
            new_parts[0] == old_parts[0]
            and new_parts[1] != old_parts[1]
        )

    def is_patch_change(
        self, old_version: str, new_version: str
    ) -> bool:
        """Check if a version bump is a patch change (patch bump only)."""
        old_parts = parse_semver(old_version)
        new_parts = parse_semver(new_version)
        return (
            new_parts[0] == old_parts[0]
            and new_parts[1] == old_parts[1]
            and new_parts[2] != old_parts[2]
        )

    # ── Diagnostics ────────────────────────────────────────────────

    def list_migrations(self) -> dict[str, list[str]]:
        """Return a mapping of tool_name → list of source versions."""
        return {
            name: sorted(versions, key=parse_semver)
            for name, versions in self._migrations.items()
        }

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"ToolVersionManager("
            f"tools={len(self._migrations)} with migrations)"
        )
