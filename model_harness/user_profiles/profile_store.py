"""
Profile Store (Phase 8) — Persistent storage for user profiles.

Manages CRUD operations for UserProfile objects with:
  - In-memory dict for fast access
  - JSON-lines file persistence (one file per user)
  - Atomic writes for crash safety
  - Search by tags and display name
  - Bulk export/import

Persistence layout:
  <storage_path>/
    <user_id>.json   (one file per user)

Thread-safety: All operations are synchronous and safe for
single-threaded async contexts (no internal locking needed).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.user_profiles.dtos import UserProfile, UserNotFoundError

logger = logging.getLogger(__name__)


class ProfileStore:
    """Persistent storage for user profiles.

    Args:
        storage_path: Directory for JSON profile files.
    """

    def __init__(self, storage_path: str = "data/user_profiles") -> None:
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        # user_id -> UserProfile
        self._profiles: dict[str, UserProfile] = {}

        # Load existing profiles from disk
        self._load_from_disk()

    # ------------------------------------------------------------------ #
    # CRUD Operations
    # ------------------------------------------------------------------ #

    def create(self, profile: UserProfile) -> str:
        """Create a new user profile.

        Args:
            profile: The UserProfile to store.

        Returns:
            The user_id.
        """
        self._profiles[profile.user_id] = profile
        self._persist(profile)
        logger.debug("Created profile for user '%s'", profile.user_id)
        return profile.user_id

    def get(self, user_id: str) -> Optional[UserProfile]:
        """Retrieve a profile by user ID.

        Args:
            user_id: User identifier.

        Returns:
            UserProfile or None if not found.
        """
        return self._profiles.get(user_id)

    def get_required(self, user_id: str) -> UserProfile:
        """Retrieve a profile, raising if not found.

        Raises:
            UserNotFoundError: If the profile doesn't exist.
        """
        profile = self.get(user_id)
        if profile is None:
            raise UserNotFoundError(user_id)
        return profile

    def update(self, user_id: str, updates: dict) -> UserProfile:
        """Update fields on an existing profile.

        Args:
            user_id: User to update.
            updates: Dict of field -> new_value.

        Returns:
            The updated UserProfile.

        Raises:
            UserNotFoundError: If the profile doesn't exist.
        """
        profile = self.get_required(user_id)

        # Apply allowed field updates
        mutable_fields = {
            "display_name", "preferences", "learned_preferences",
            "preference_scores", "tags", "metadata",
            "interaction_count", "positive_feedback_count",
            "negative_feedback_count",
        }
        for key, value in updates.items():
            if key in mutable_fields:
                setattr(profile, key, value)

        profile.updated_at = datetime.now()
        self._persist(profile)
        return profile

    def delete(self, user_id: str) -> bool:
        """Delete a user profile.

        Args:
            user_id: User to delete.

        Returns:
            True if deleted, False if not found.
        """
        if user_id not in self._profiles:
            return False

        del self._profiles[user_id]
        # Remove from disk
        filepath = self._user_filepath(user_id)
        if filepath.exists():
            filepath.unlink()
        logger.debug("Deleted profile for user '%s'", user_id)
        return True

    def exists(self, user_id: str) -> bool:
        """Check if a profile exists."""
        return user_id in self._profiles

    # ------------------------------------------------------------------ #
    # Search
    # ------------------------------------------------------------------ #

    def search(
        self,
        *,
        tag: Optional[str] = None,
        display_name_contains: Optional[str] = None,
    ) -> list[UserProfile]:
        """Search profiles by tag or display name.

        Args:
            tag: Filter by tag (case-insensitive).
            display_name_contains: Filter by display name substring.

        Returns:
            List of matching profiles.
        """
        results = list(self._profiles.values())

        if tag is not None:
            tag_lower = tag.lower()
            results = [
                p for p in results
                if any(t.lower() == tag_lower for t in p.tags)
            ]

        if display_name_contains is not None:
            dn_lower = display_name_contains.lower()
            results = [
                p for p in results
                if dn_lower in p.display_name.lower()
            ]

        return results

    # ------------------------------------------------------------------ #
    # Bulk Operations
    # ------------------------------------------------------------------ #

    def count(self) -> int:
        """Return the total number of profiles."""
        return len(self._profiles)

    def list_user_ids(self) -> list[str]:
        """Return all user IDs."""
        return list(self._profiles.keys())

    def export_all(self) -> list[dict]:
        """Export all profiles as a list of dicts."""
        return [p.to_dict() for p in self._profiles.values()]

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def _user_filepath(self, user_id: str) -> Path:
        """Return the file path for a user's profile."""
        # Sanitize user_id for filesystem safety
        safe_id = user_id.replace("/", "_").replace("\\", "_").replace(":", "_")
        return self.storage_path / f"{safe_id}.json"

    def _persist(self, profile: UserProfile) -> None:
        """Write a profile to disk atomically."""
        filepath = self._user_filepath(profile.user_id)
        data = json.dumps(profile.to_dict(), indent=2, default=str)
        # Atomic write: write to temp file then rename
        tmp = filepath.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(filepath)

    def _load_from_disk(self) -> int:
        """Load all profiles from disk.

        Returns:
            Number of profiles loaded.
        """
        loaded = 0
        for filepath in self.storage_path.glob("*.json"):
            try:
                data = json.loads(filepath.read_text(encoding="utf-8"))
                profile = UserProfile.from_dict(data)
                self._profiles[profile.user_id] = profile
                loaded += 1
            except (json.JSONDecodeError, KeyError, ValueError) as e:
                logger.warning("Failed to load profile from %s: %s", filepath, e)
        if loaded:
            logger.info("Loaded %d user profiles from %s", loaded, self.storage_path)
        return loaded
