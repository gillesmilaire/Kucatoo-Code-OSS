"""
Skill Registry - Central catalog for all available skills.

Supports:
  - YAML file persistence (load/save per skill)
  - Multi-version registration (same id, different semver)
  - Semantic versioning with latest resolution
  - Tag-based filtering and text search
  - Transitive dependency resolution
  - Circular dependency detection
  - Deprecation tracking
  - Signature verification for code-signed skills
  - Rollback to previous versions

This module implements AC-6.1 through AC-6.4, AC-6.11 through AC-6.18, AC-6.22.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

from model_harness.skills.dtos import (
    CompositionDepthExceededError,
    CircularDependencyError,
    SkillDefinition,
    SkillNotFoundError,
    SkillSignatureError,
    SkillType,
)

logger = logging.getLogger(__name__)

# Maximum composition depth to prevent infinite recursion (AC-6.11)
MAX_COMPOSITION_DEPTH = 5

# Semver regex for sorting
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def _semver_key(version: str) -> tuple[int, int, int]:
    """Parse version string into a sortable tuple."""
    m = _SEMVER_RE.match(version.strip())
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


class SkillRegistry:
    """Central registry for discovering, loading, and managing skills.

    Skills are stored in a nested dict: ``{id: {version: SkillDefinition}}``.
    ``get(id)`` without a version returns the latest non-deprecated version.

    Args:
        storage_path: Directory for YAML skill persistence.
    """

    def __init__(self, storage_path: str = "skills") -> None:
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        # id -> {version_str -> SkillDefinition}
        self._skills: dict[str, dict[str, SkillDefinition]] = {}

    # ------------------------------------------------------------------
    # Registration (AC-6.1, AC-6.2)
    # ------------------------------------------------------------------

    def register(
        self,
        skill: SkillDefinition,
        *,
        persist: bool = True,
        admission: str = "committed",
    ) -> str:
        """Register a skill definition.

        Overwrites if same id+version exists.

        Args:
            skill: The SkillDefinition to register.
            persist: If True, write to disk as YAML.
            admission: Verification-gated admission status. "committed"
                (default) is immediately resolvable/executable; "candidate"
                is registered but excluded from get/search/list/execute
                until promoted via :meth:`commit`. Call-site policy:
                built-in catalog and explicit user registrations stay
                committed; only automated/run-mined skill candidates
                should pass "candidate".

        Returns:
            The registry key ``"id@version"``.
        """
        skill.admission = admission
        if skill.id not in self._skills:
            self._skills[skill.id] = {}
        self._skills[skill.id][skill.version] = skill

        if persist:
            self._persist(skill)

        logger.debug(
            "Registered skill '%s' v%s (type=%s, tags=%s, admission=%s)",
            skill.id, skill.version, skill.skill_type.value, skill.tags,
            skill.admission,
        )
        return f"{skill.id}@{skill.version}"

    def deregister(self, skill_id: str, version: Optional[str] = None) -> bool:
        """Remove a skill (or specific version) from the registry.

        AC-6.4: Removing one version leaves other versions intact.

        Args:
            skill_id: The skill ID to remove.
            version: Specific version to remove. If None, removes ALL versions.

        Returns:
            True if any skill was removed.
        """
        if skill_id not in self._skills:
            return False

        if version is not None:
            # Remove specific version
            if version not in self._skills[skill_id]:
                return False
            del self._skills[skill_id][version]
            # Delete the file
            filepath = self.storage_path / f"{skill_id}@v{version}.yaml"
            if filepath.exists():
                filepath.unlink()
            # If no versions left, remove the key
            if not self._skills[skill_id]:
                del self._skills[skill_id]
            logger.debug("Deregistered skill '%s' v%s", skill_id, version)
            return True
        else:
            # Remove all versions
            del self._skills[skill_id]
            # Delete all matching files
            for fp in self.storage_path.glob(f"{skill_id}@v*.yaml"):
                fp.unlink()
            logger.debug("Deregistered skill '%s' (all versions)", skill_id)
            return True

    # ------------------------------------------------------------------
    # Lookup (AC-6.2, AC-6.14)
    # ------------------------------------------------------------------

    def get(
        self,
        skill_id: str,
        version: Optional[str] = None,
        *,
        include_candidates: bool = False,
    ) -> Optional[SkillDefinition]:
        """Retrieve a skill by ID and optionally version.

        AC-6.2: Without version, returns the latest non-deprecated version.
        AC-6.14: Deprecated versions only returned when explicitly requested.
        Candidate (uncommitted) versions are excluded from latest
        resolution unless ``include_candidates=True`` (verification-gated
        admission; mirrors how ``deprecated`` is honored).

        Args:
            skill_id: Skill ID.
            version: Specific version (e.g. "1.0.0"). If None, returns latest.
            include_candidates: If False, exclude candidate skills.

        Returns:
            SkillDefinition or None if not found.
        """
        versions = self._skills.get(skill_id)
        if not versions:
            return None

        if version is not None:
            skill = versions.get(version)
            if (
                skill is not None
                and not include_candidates
                and skill.admission != "committed"
            ):
                return None
            return skill

        # Latest resolution: non-deprecated versions first (AC-6.2);
        # fall back to deprecated ones only when nothing else exists.
        pool = [(v, s) for v, s in versions.items() if not s.deprecated]
        if not pool:
            pool = list(versions.items())

        # Admission gate: candidates only when explicitly requested.
        if not include_candidates:
            pool = [(v, s) for v, s in pool if s.admission == "committed"]
        if not pool:
            return None

        pool.sort(key=lambda x: _semver_key(x[0]), reverse=True)
        return pool[0][1]

    def get_required(
        self,
        skill_id: str,
        version: Optional[str] = None,
        *,
        include_candidates: bool = False,
    ) -> SkillDefinition:
        """Like get(), but raises SkillNotFoundError if missing."""
        skill = self.get(skill_id, version, include_candidates=include_candidates)
        if skill is None:
            raise SkillNotFoundError(skill_id)
        return skill

    def get_versions(self, skill_id: str) -> list[str]:
        """Return all registered versions for a skill."""
        return list(self._skills.get(skill_id, {}).keys())

    # ------------------------------------------------------------------
    # Search & Discovery (AC-6.3, AC-6.22)
    # ------------------------------------------------------------------

    def search(
        self,
        query: str = "",
        tags: Optional[list[str]] = None,
        skill_type: Optional[SkillType] = None,
        include_deprecated: bool = False,
        include_candidates: bool = False,
        limit: int = 10,
    ) -> list[SkillDefinition]:
        """Search skills by text, tags, and/or type.

        AC-6.3: ``search(query="code", tags=["review"])`` returns skills
        matching BOTH criteria, sorted by relevance score.

        Scoring:
          +10  query matches name
          +5   query matches description
          +3   query matches a tag

        When a query is provided, only skills with score > 0 are returned.
        When no query is provided, all skills passing tag/type filters are returned.

        Args:
            query: Text to search in name, description, and tags.
            tags: If given, skill must have at least one of these tags.
            skill_type: If given, filter by skill type.
            include_deprecated: If False, exclude deprecated skills.
            include_candidates: If False, exclude candidate (uncommitted)
                skills — the default for discovery and execution.
            limit: Maximum results.

        Returns:
            List of SkillDefinition sorted by relevance score.
        """
        results: list[tuple[int, SkillDefinition]] = []

        for skill_id, versions in self._skills.items():
            for version, skill in versions.items():
                # Skip deprecated unless explicitly requested
                if not include_deprecated and skill.deprecated:
                    continue

                # Skip candidates unless explicitly requested
                if not include_candidates and skill.admission != "committed":
                    continue

                # Filter by tags (must match at least one)
                if tags:
                    if not any(t in skill.tags for t in tags):
                        continue

                # Filter by skill type
                if skill_type and skill.skill_type != skill_type:
                    continue

                # Score by query
                score = 0
                if query:
                    ql = query.lower()
                    if ql in skill.name.lower():
                        score += 10
                    if ql in skill.description.lower():
                        score += 5
                    for tag in skill.tags:
                        if ql in tag.lower():
                            score += 3

                # When a query is provided, exclude non-matching skills (score=0)
                if query and score == 0:
                    continue

                results.append((score, skill))

        # Sort by score desc, then version desc
        results.sort(
            key=lambda x: (-x[0], _semver_key(x[1].version)),
        )
        return [s for _, s in results[:limit]]

    def list_skills(
        self,
        skill_type: Optional[SkillType] = None,
        include_deprecated: bool = False,
        include_candidates: bool = False,
    ) -> list[SkillDefinition]:
        """List all registered skills, optionally filtered.

        AC-6.22: ``list(skill_type="tool")`` returns all TOOL skills.

        Args:
            skill_type: Filter by skill type.
            include_deprecated: If False, exclude deprecated skills.
            include_candidates: If False, exclude candidate (uncommitted)
                skills.

        Returns:
            List of SkillDefinition (latest version only per skill).
        """
        result = []
        for skill_id in self._skills:
            skill = self.get(skill_id, include_candidates=include_candidates)
            if skill is None and include_deprecated:
                # All deprecated - get latest deprecated
                versions = self._skills[skill_id]
                best = max(versions.values(), key=lambda s: _semver_key(s.version))
                skill = best
            if skill is None:
                continue
            if skill_type and skill.skill_type != skill_type:
                continue
            if not include_deprecated and skill.deprecated:
                continue
            if not include_candidates and skill.admission != "committed":
                continue
            result.append(skill)
        return result

    def list_by_tag(self, tag: str) -> list[SkillDefinition]:
        """List all skills with a specific tag."""
        return [
            s for s in self.list_skills(include_deprecated=True)
            if tag in s.tags
        ]

    def list_installed(self) -> list[dict]:
        """List all skills as dicts (for ISkillLibrary.list_skills)."""
        return [s.to_dict() for s in self.list_skills()]

    # ------------------------------------------------------------------
    # Verification-gated admission
    # ------------------------------------------------------------------

    @staticmethod
    def is_production_skill(skill: SkillDefinition) -> bool:
        """Identify content requiring the separate production proof flow."""
        names = {
            skill.tool_name, skill.agent_type, *list(skill.required_tools or [])
        }
        return (
            skill.admission == "production"
            or bool({"production", "production_ops"}.intersection(skill.tags))
            or any(
                name == "production_ops" or name.startswith("production_")
                for name in names if name
            )
        )

    def commit(
        self,
        skill_id: str,
        version: Optional[str] = None,
        *,
        reviewer: str = "",
        production_proof: Any = None,
        provenance_hook: Any = None,
    ) -> bool:
        """Promote reviewed content without changing its content signature.

        Production content is never promoted by the ordinary commit flow. A
        future parent/server proof endpoint may supply ``production_proof``;
        it is deliberately not accepted from skill YAML or request bodies.
        """
        versions = self._skills.get(skill_id)
        if not versions:
            return False

        if version is not None:
            skill = versions.get(version)
            if skill is None:
                return False
        else:
            pool = [
                s for s in versions.values() if s.admission != "committed"
            ] or list(versions.values())
            skill = max(pool, key=lambda s: _semver_key(s.version))

        production = self.is_production_skill(skill)
        if production and not production_proof:
            raise PermissionError(
                "Production skill promotion requires separate verified proof"
            )
        skill.reviewer = reviewer
        skill.review_digest = skill.compute_signature()
        skill.admission = "production" if production else "committed"
        self._persist(skill)
        if provenance_hook is not None:
            provenance_hook("skill_commit", {
                "skill_id": skill.id,
                "version": skill.version,
                "reviewer": reviewer,
                "digest": skill.review_digest,
                "admission": skill.admission,
            })
        logger.info(
            "Committed skill '%s' v%s (admission=%s, reviewer=%s)",
            skill_id, skill.version, skill.admission, reviewer,
        )
        return True

    def list_candidates(self) -> list[SkillDefinition]:
        """List all candidate (uncommitted) skill versions — admin view."""
        return [
            s
            for versions in self._skills.values()
            for s in versions.values()
            if s.admission not in {"committed", "production"}
        ]

    # ------------------------------------------------------------------
    # Deprecation & Rollback (AC-6.14, AC-6.15)
    # ------------------------------------------------------------------

    def deprecate(self, skill_id: str, version: str) -> bool:
        """Mark a skill version as deprecated (AC-6.14).

        Deprecated versions are excluded from latest resolution
        unless explicitly requested.

        Returns:
            True if the skill was found and marked.
        """
        versions = self._skills.get(skill_id)
        if not versions or version not in versions:
            return False
        versions[version].deprecated = True
        self._persist(versions[version])
        logger.info("Deprecated skill '%s' v%s", skill_id, version)
        return True

    def rollback(self, skill_id: str) -> Optional[str]:
        """Revert to the previous (second-latest) version.

        AC-6.15: After rollback, get(skill_id) returns the reverted version.
        This is achieved by marking the latest version as deprecated.

        Returns:
            The version string that is now active, or None if no rollback
            was possible (fewer than 2 versions).
        """
        versions = self._skills.get(skill_id)
        if not versions or len(versions) < 2:
            return None

        sorted_versions = sorted(
            versions.items(), key=lambda x: _semver_key(x[0]), reverse=True
        )

        latest_version, latest_skill = sorted_versions[0]
        prev_version, prev_skill = sorted_versions[1]

        # Mark latest as deprecated so get() returns previous
        latest_skill.deprecated = True
        self._persist(latest_skill)

        logger.info(
            "Rolled back skill '%s': %s -> %s",
            skill_id, latest_version, prev_version,
        )
        return prev_version

    # ------------------------------------------------------------------
    # Dependency Resolution (AC-6.11, AC-6.12)
    # ------------------------------------------------------------------

    def get_dependencies(
        self,
        skill_id: str,
        version: Optional[str] = None,
        max_depth: int = MAX_COMPOSITION_DEPTH,
    ) -> list[str]:
        """Get all transitive skill dependencies.

        AC-6.12: Detects circular dependencies and raises CircularDependencyError.

        Args:
            skill_id: Skill to resolve dependencies for.
            version: Specific version (optional).
            max_depth: Maximum traversal depth (AC-6.11).

        Returns:
            List of dependency skill IDs.
        """
        deps: set[str] = set()
        self._resolve_deps_recursive(
            skill_id, version, deps, set(), [], max_depth, 0
        )
        return list(deps)

    def _resolve_deps_recursive(
        self,
        skill_id: str,
        version: Optional[str],
        deps: set[str],
        visited: set[str],
        path: list[str],
        max_depth: int,
        current_depth: int,
    ) -> None:
        """Recursively resolve dependencies with cycle + depth detection."""
        # Check depth
        if current_depth > max_depth:
            raise CompositionDepthExceededError(current_depth, max_depth)

        # Check for circular dependency
        if skill_id in path:
            cycle = path[path.index(skill_id):] + [skill_id]
            raise CircularDependencyError(cycle)

        skill = self.get(skill_id, version)
        if not skill:
            return

        for sub_id in skill.sub_skills:
            deps.add(sub_id)
            self._resolve_deps_recursive(
                sub_id, None, deps, visited, path + [skill_id],
                max_depth, current_depth + 1,
            )

    def check_circular_dependency(self, skill_id: str) -> bool:
        """Check if a skill has a circular dependency.

        Returns:
            True if circular dependency detected.
        """
        try:
            self.get_dependencies(skill_id)
            return False
        except CircularDependencyError:
            return True

    # ------------------------------------------------------------------
    # Signature Verification (AC-6.18)
    # ------------------------------------------------------------------

    def verify_signature(self, skill: SkillDefinition) -> bool:
        """Verify a code-signed skill's SHA256 hash.

        AC-6.18: If the skill has a signature and it doesn't match the
        computed hash, the skill is tampered - reject.

        Args:
            skill: The skill to verify.

        Returns:
            True if signature matches or no signature present.

        Raises:
            SkillSignatureError: If signature is present but doesn't match.
        """
        if not skill.signature:
            return True  # No signature - unsigned, skip verification

        computed = skill.compute_signature()
        if computed == skill.signature:
            return True

        # Older signatures included lifecycle fields. Try only the known
        # lifecycle transitions while keeping every content field exact; a
        # promote/withdraw therefore cannot invalidate otherwise valid content.
        admissions = tuple(dict.fromkeys((
            skill.admission, "candidate", "committed", "production",
        )))
        deprecated_states = tuple(dict.fromkeys((
            skill.deprecated, False, True,
        )))
        for include_admission in (True, False):
            for admission in admissions:
                for deprecated in deprecated_states:
                    legacy = skill.compute_legacy_signature(
                        admission=admission,
                        deprecated=deprecated,
                        include_admission=include_admission,
                    )
                    if legacy == skill.signature:
                        return True
        raise SkillSignatureError(skill.id, skill.signature, computed)

    # ------------------------------------------------------------------
    # YAML Persistence (AC-6.1)
    # ------------------------------------------------------------------

    def load_catalog(self) -> int:
        """Load all YAML skill files from the storage directory.

        Returns:
            Number of skills loaded.
        """
        count = 0
        for filepath in self.storage_path.glob("*.yaml"):
            try:
                data = self._read_yaml(filepath)
                skill = self._yaml_to_skill(data)
                # Preserve the admission status stored in the YAML.
                self.register(skill, persist=False, admission=skill.admission)
                count += 1
            except Exception as e:
                logger.warning("Failed to load skill %s: %s", filepath, e)
        if count:
            logger.info("Loaded %d skills from %s", count, self.storage_path)
        return count

    def _persist(self, skill: SkillDefinition) -> None:
        """Write a skill to a YAML file."""
        filepath = self.storage_path / f"{skill.id}@v{skill.version}.yaml"
        data = self._skill_to_yaml(skill)
        self._write_yaml(filepath, data)

    def _skill_to_yaml(self, skill: SkillDefinition) -> dict:
        """Convert SkillDefinition to YAML-compatible dict."""
        d = skill.to_dict()
        d["type"] = d.pop("skill_type")
        return {"skill": d}

    def _yaml_to_skill(self, data: dict) -> SkillDefinition:
        """Parse YAML dict into SkillDefinition."""
        sd = data.get("skill", data)
        return SkillDefinition.from_dict(sd)

    def _read_yaml(self, filepath: Path) -> dict:
        """Read YAML from file."""
        try:
            import yaml
        except ImportError:
            # Fallback: JSON
            import json
            return json.loads(filepath.read_text(encoding="utf-8"))
        return yaml.safe_load(filepath.read_text(encoding="utf-8"))

    def _write_yaml(self, filepath: Path, data: dict) -> None:
        """Write YAML to file."""
        try:
            import yaml
            filepath.write_text(
                yaml.dump(data, default_flow_style=False, sort_keys=False),
                encoding="utf-8",
            )
        except ImportError:
            import json
            filepath.write_text(
                json.dumps(data, indent=2),
                encoding="utf-8",
            )

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def count(self) -> int:
        """Return total number of unique skill IDs."""
        return len(self._skills)

    def total_versions(self) -> int:
        """Return total number of skill versions."""
        return sum(len(v) for v in self._skills.values())

    def __repr__(self) -> str:
        return f"SkillRegistry(skills={self.count()}, versions={self.total_versions()})"
