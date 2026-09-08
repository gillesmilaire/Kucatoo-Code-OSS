"""
Model Harness — Phase 8: User Personalization

UserProfiles facade — the top-level entry point for all user-profile and
preference-management operations.

This module composes ProfileStore, InteractionHistory, and
PreferenceLearner into a single cohesive interface that implements the
IUserProfiles protocol defined in ``model_harness.core.interfaces``.

Quick start::

    from model_harness.user_profiles.system import UserProfiles

    profiles = UserProfiles()

    # Protocol methods (async)
    await profiles.create_profile("user_1", display_name="Alice")
    await profiles.record_interaction("user_1", query="hi", response="Hello!")
    context = await profiles.get_system_prompt_context("user_1")

    # Extended API (sync)
    profiles.set_preference("user_1", "model_preference", "deepseek-v4-pro")
    profiles.learn_preferences("user_1")
    stats = profiles.get_model_usage_stats("user_1")
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from model_harness.core.interfaces import IUserProfiles
from model_harness.user_profiles.dtos import (
    FeedbackType,
    InteractionRecord,
    PreferenceCategory,
    PreferenceValidationError,
    PreferenceSnapshot,
    PreferenceUpdate,
    UserProfile,
    UserProfileError,
)
from model_harness.user_profiles.interaction_history import InteractionHistory
from model_harness.user_profiles.preference_learner import PreferenceLearner
from model_harness.user_profiles.profile_store import ProfileStore

logger = logging.getLogger(__name__)


class UserProfiles(IUserProfiles):
    """Phase 8 User Personalization facade.

    Implements the IUserProfiles protocol, composing the profile store,
    interaction history, and preference learner into a single interface
    that plugs into ModelHarness.

    Args:
        profile_storage_path: Directory for profile JSON files.
        history_max_per_user: Maximum interactions kept per user.
        history_storage_path: Optional directory for history persistence.
        min_evidence: Minimum interactions before preference inference.
        min_confidence: Minimum confidence for learned preferences.
        load_on_init: If True, load profiles and histories from disk.
    """

    def __init__(
        self,
        profile_storage_path: str = "data/user_profiles",
        history_max_per_user: int = 500,
        history_storage_path: Optional[str] = None,
        min_evidence: int = 3,
        min_confidence: float = 0.3,
        load_on_init: bool = True,
    ) -> None:
        self.profile_store = ProfileStore(
            storage_path=profile_storage_path,
        )
        self.interaction_history = InteractionHistory(
            max_per_user=history_max_per_user,
            storage_path=history_storage_path,
        )
        self.preference_learner = PreferenceLearner(
            min_evidence=min_evidence,
            min_confidence=min_confidence,
        )

        if load_on_init and history_storage_path:
            for user_id in self.profile_store.list_user_ids():
                loaded = self.interaction_history.load_user(user_id)
                if loaded:
                    logger.debug(
                        "Loaded %d interactions for user '%s'",
                        loaded, user_id,
                    )

        logger.info(
            "UserProfiles initialized: %d profiles",
            self.profile_store.count(),
        )

    # ------------------------------------------------------------------ #
    # IUserProfiles Protocol Implementation (async)
    # ------------------------------------------------------------------ #

    async def create_profile(
        self,
        user_id: str,
        *,
        display_name: str = "",
        preferences: Optional[dict] = None,
    ) -> None:
        """Create a new user profile.

        If the profile already exists, it is updated instead.

        Args:
            user_id: Unique user identifier.
            display_name: Human-readable name.
            preferences: Initial explicit preferences.

        Raises:
            UserProfileError: If user_id is empty.
        """
        if not user_id:
            raise UserProfileError(
                code="INVALID_USER_ID",
                message="user_id must be non-empty",
                user_id="",
            )

        if self.profile_store.exists(user_id):
            logger.debug("Profile for '%s' already exists, updating", user_id)
            updates: dict[str, Any] = {}
            if display_name:
                updates["display_name"] = display_name
            if preferences:
                updates["preferences"] = preferences
            if updates:
                self.profile_store.update(user_id, updates)
            return

        profile = UserProfile(
            user_id=user_id,
            display_name=display_name,
            preferences=preferences or {},
        )
        self.profile_store.create(profile)
        logger.info("Created profile for user '%s'", user_id)

    async def get_profile(self, user_id: str) -> Optional[dict]:
        """Get a user profile as a dict.

        Args:
            user_id: User identifier.

        Returns:
            Profile dict or None if not found.
        """
        profile = self.profile_store.get(user_id)
        if profile is None:
            return None
        return profile.to_dict()

    async def record_interaction(
        self,
        user_id: str,
        *,
        query: str = "",
        response: str = "",
        feedback: Optional[str] = None,
        model_used: str = "",
    ) -> None:
        """Record a user interaction for preference learning.

        Auto-creates the profile if it doesn't exist.

        Args:
            user_id: User identifier.
            query: User's query text.
            response: Assistant's response text.
            feedback: Feedback type string (e.g., "thumbs_up").
            model_used: Model ID that handled the request.
        """
        # Parse feedback string to enum
        feedback_enum = FeedbackType.NONE
        if feedback:
            try:
                feedback_enum = FeedbackType(feedback)
            except ValueError:
                logger.warning(
                    "Unknown feedback type '%s' for user '%s', "
                    "defaulting to NONE",
                    feedback, user_id,
                )

        interaction = InteractionRecord(
            user_id=user_id,
            query=query,
            response=response,
            feedback=feedback_enum,
            model_used=model_used,
        )
        self.interaction_history.record(interaction)

        # Update profile counters
        if self.profile_store.exists(user_id):
            profile = self.profile_store.get_required(user_id)
            updates: dict[str, Any] = {
                "interaction_count": profile.interaction_count + 1,
            }
            # Update feedback counters
            positive_types = {
                FeedbackType.THUMBS_UP,
                FeedbackType.EXPLICIT_POSITIVE,
                FeedbackType.IMPLICIT_POSITIVE,
            }
            negative_types = {
                FeedbackType.THUMBS_DOWN,
                FeedbackType.EXPLICIT_NEGATIVE,
                FeedbackType.IMPLICIT_NEGATIVE,
            }
            if feedback_enum in positive_types:
                updates["positive_feedback_count"] = (
                    profile.positive_feedback_count + 1
                )
            elif feedback_enum in negative_types:
                updates["negative_feedback_count"] = (
                    profile.negative_feedback_count + 1
                )
            self.profile_store.update(user_id, updates)

        logger.debug(
            "Recorded interaction for user '%s' (feedback=%s, model=%s)",
            user_id, feedback_enum.value, model_used,
        )

        # Auto-trigger heuristic preference learning (M6 fix). The
        # learner is cheap and synchronous (a linear scan of at most
        # ``history_max_per_user`` records), so calling it from this
        # async method is safe. Throttled to every ``min_evidence``-th
        # interaction so we don't rewrite the profile on every message.
        if self.profile_store.exists(user_id):
            threshold = max(1, self.preference_learner.min_evidence)
            count = self.interaction_history.count(user_id)
            if count >= threshold and count % threshold == 0:
                try:
                    self.learn_preferences(user_id)
                except Exception as e:
                    logger.warning(
                        "Auto preference learning failed for user '%s': %s",
                        user_id, e,
                    )

    async def get_system_prompt_context(self, user_id: str) -> str:
        """Get personalization context for system prompts.

        Generates a human-readable context string summarizing the user's
        preferences, learned preferences, and interaction statistics.
        This can be prepended to the system prompt to personalize responses.

        Args:
            user_id: User identifier.

        Returns:
            Personalization context string. Empty if user not found or
            no preferences.
        """
        profile = self.profile_store.get(user_id)
        if profile is None:
            return ""

        merged = profile.merge_preferences()
        if not merged and profile.interaction_count == 0:
            return ""

        lines: list[str] = []

        # User identity
        if profile.display_name:
            lines.append(f"User: {profile.display_name}")

        # Explicit preferences
        if profile.preferences:
            lines.append("Preferences:")
            for key, value in profile.preferences.items():
                lines.append(f"  - {key}: {value}")

        # Learned preferences (only those not overridden by explicit)
        learned_only = {
            k: v for k, v in profile.learned_preferences.items()
            if k not in profile.preferences
        }
        if learned_only:
            lines.append("Learned preferences:")
            for key, value in learned_only.items():
                score = profile.preference_scores.get(key, 0)
                pct = int(score * 100)
                lines.append(f"  - {key}: {value} (confidence: {pct}%)")

        # Interaction context
        if profile.interaction_count > 0:
            lines.append(
                f"Total interactions: {profile.interaction_count}"
            )
            if profile.positive_feedback_count > 0:
                lines.append(
                    f"Positive feedback: {profile.positive_feedback_count}"
                )

        return "\n".join(lines)

    # ------------------------------------------------------------------ #
    # Extended Profile Management (sync)
    # ------------------------------------------------------------------ #

    def get_profile_object(self, user_id: str) -> Optional[UserProfile]:
        """Get the raw UserProfile object (not a dict).

        Args:
            user_id: User identifier.

        Returns:
            UserProfile or None.
        """
        return self.profile_store.get(user_id)

    def get_profile_required(self, user_id: str) -> UserProfile:
        """Get profile, raising if not found.

        Raises:
            UserNotFoundError: If profile doesn't exist.
        """
        return self.profile_store.get_required(user_id)

    async def delete_profile(self, user_id: str) -> bool:
        """Delete a user profile and clear their interaction history.

        Args:
            user_id: User to delete.

        Returns:
            True if deleted, False if not found.
        """
        self.interaction_history.clear(user_id)
        return self.profile_store.delete(user_id)

    async def update_profile(
        self,
        user_id: str,
        updates: dict,
    ) -> dict:
        """Update fields on an existing profile.

        Args:
            user_id: User to update.
            updates: Dict of field -> new_value.

        Returns:
            Updated profile dict.

        Raises:
            UserNotFoundError: If profile doesn't exist.
        """
        profile = self.profile_store.update(user_id, updates)
        return profile.to_dict()

    def exists(self, user_id: str) -> bool:
        """Check if a profile exists."""
        return self.profile_store.exists(user_id)

    def search_profiles(
        self,
        *,
        tag: Optional[str] = None,
        display_name_contains: Optional[str] = None,
    ) -> list[dict]:
        """Search profiles by tag or display name.

        Returns:
            List of matching profile dicts.
        """
        results = self.profile_store.search(
            tag=tag,
            display_name_contains=display_name_contains,
        )
        return [p.to_dict() for p in results]

    def add_tag(self, user_id: str, tag: str) -> None:
        """Add a tag to a user profile.

        Args:
            user_id: User to tag.
            tag: Tag to add.
        """
        profile = self.profile_store.get_required(user_id)
        if tag not in profile.tags:
            new_tags = list(profile.tags)
            new_tags.append(tag)
            self.profile_store.update(user_id, {"tags": new_tags})

    def remove_tag(self, user_id: str, tag: str) -> bool:
        """Remove a tag from a user profile.

        Returns:
            True if the tag was present and removed.
        """
        profile = self.profile_store.get_required(user_id)
        if tag not in profile.tags:
            return False
        new_tags = [t for t in profile.tags if t != tag]
        self.profile_store.update(user_id, {"tags": new_tags})
        return True

    def set_metadata(self, user_id: str, key: str, value: Any) -> None:
        """Set a metadata key on a profile.

        Args:
            user_id: User identifier.
            key: Metadata key.
            value: Metadata value (must be JSON-serializable).
        """
        profile = self.profile_store.get_required(user_id)
        new_metadata = dict(profile.metadata)
        new_metadata[key] = value
        self.profile_store.update(user_id, {"metadata": new_metadata})

    def get_metadata(self, user_id: str, key: str, default: Any = None) -> Any:
        """Get a metadata value from a profile.

        Returns:
            Metadata value or default if not found.
        """
        profile = self.profile_store.get_required(user_id)
        return profile.metadata.get(key, default)

    # ------------------------------------------------------------------ #
    # Preference Management (sync)
    # ------------------------------------------------------------------ #

    def set_preference(
        self,
        user_id: str,
        key: str,
        value: Any,
    ) -> None:
        """Set an explicit user preference.

        Explicit preferences override any learned preferences for the
        same key.

        Args:
            user_id: User identifier.
            key: Preference key (e.g., "model_preference").
            value: Preference value.

        Raises:
            PreferenceValidationError: If the key/value fails validation.
            UserNotFoundError: If profile doesn't exist.
        """
        self._validate_preference(key, value, user_id)

        profile = self.profile_store.get_required(user_id)
        new_prefs = dict(profile.preferences)
        new_prefs[key] = value
        self.profile_store.update(user_id, {"preferences": new_prefs})
        logger.debug(
            "Set preference '%s'='%s' for user '%s'",
            key, value, user_id,
        )

    def remove_preference(self, user_id: str, key: str) -> bool:
        """Remove an explicit preference.

        After removal, a learned preference for the same key (if any)
        will become active again.

        Args:
            user_id: User identifier.
            key: Preference key to remove.

        Returns:
            True if the preference existed and was removed.
        """
        profile = self.profile_store.get_required(user_id)
        if key not in profile.preferences:
            return False
        new_prefs = dict(profile.preferences)
        del new_prefs[key]
        self.profile_store.update(user_id, {"preferences": new_prefs})
        return True

    def get_preference(self, user_id: str, key: str, default: Any = None) -> Any:
        """Get a single preference value.

        Checks explicit preferences first, then learned preferences.

        Returns:
            Preference value or default.
        """
        profile = self.profile_store.get_required(user_id)
        if key in profile.preferences:
            return profile.preferences[key]
        if key in profile.learned_preferences:
            return profile.learned_preferences[key]
        return default

    def get_merged_preferences(self, user_id: str) -> dict:
        """Get explicit preferences merged with learned ones.

        Explicit preferences take priority. Learned preferences fill gaps.

        Returns:
            Merged preference dict.
        """
        profile = self.profile_store.get_required(user_id)
        return profile.merge_preferences()

    def learn_preferences(self, user_id: str) -> list[PreferenceUpdate]:
        """Run heuristic preference inference on a user's history.

        NOTE: this is **heuristic inference, not machine learning** —
        the PreferenceLearner applies four hand-written rules (usage
        counts, length cutoffs, hardcoded model tiers) rather than a
        trained model. See ``preference_learner.py`` for details.

        Analyzes interactions and updates learned_preferences on the
        profile. Explicit preferences are not overwritten. Called
        automatically every ``min_evidence``-th recorded interaction,
        and can also be invoked manually.

        Args:
            user_id: User to learn preferences for.

        Returns:
            List of PreferenceUpdate proposals that were applied.
        """
        profile = self.profile_store.get_required(user_id)

        # Get full interaction history
        records = list(
            self.interaction_history._history.get(user_id, [])
        )

        if not records:
            return []

        # Run the learner
        proposals = self.preference_learner.analyze(
            records,
            explicit_preferences=profile.preferences,
        )

        # Apply proposals to learned_preferences
        if proposals:
            new_learned = dict(profile.learned_preferences)
            new_scores = dict(profile.preference_scores)

            for proposal in proposals:
                # Don't override explicit preferences
                if proposal.key in profile.preferences:
                    continue
                new_learned[proposal.key] = proposal.value
                new_scores[proposal.key] = proposal.confidence

            self.profile_store.update(user_id, {
                "learned_preferences": new_learned,
                "preference_scores": new_scores,
            })

            logger.info(
                "Learned %d preferences for user '%s'",
                len(proposals), user_id,
            )

        return proposals

    def _validate_preference(
        self,
        key: str,
        value: Any,
        user_id: str,
    ) -> None:
        """Validate a preference key/value pair.

        Raises:
            PreferenceValidationError: If validation fails.
        """
        # Temperature must be numeric if set
        if key == PreferenceCategory.TEMPERATURE.value:
            if isinstance(value, (int, float)):
                if not 0.0 <= float(value) <= 2.0:
                    raise PreferenceValidationError(
                        user_id, key,
                        f"temperature must be in [0.0, 2.0], got {value}",
                    )
            elif isinstance(value, str) and value not in ("high", "low"):
                raise PreferenceValidationError(
                    user_id, key,
                    "temperature string must be 'high' or 'low'",
                )

        # Max tokens must be positive int
        if key == PreferenceCategory.MAX_TOKENS.value:
            if not isinstance(value, int) or value <= 0:
                raise PreferenceValidationError(
                    user_id, key,
                    f"max_tokens must be a positive integer, got {value}",
                )

        # Key must be non-empty
        if not key:
            raise PreferenceValidationError(
                user_id, key, "preference key must be non-empty",
            )

    # ------------------------------------------------------------------ #
    # Interaction History (sync convenience methods)
    # ------------------------------------------------------------------ #

    def get_interaction_history(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]:
        """Get interaction history for a user.

        Args:
            user_id: User identifier.
            limit: Maximum records to return.
            offset: Number of records to skip.

        Returns:
            List of interaction dicts, newest first.
        """
        records = self.interaction_history.get_user_history(
            user_id, limit=limit, offset=offset,
        )
        return [r.to_dict() for r in records]

    def search_interactions(
        self,
        user_id: str,
        *,
        session_id: Optional[str] = None,
        model_used: Optional[str] = None,
        feedback: Optional[str] = None,
        domain: Optional[str] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: int = 50,
    ) -> list[dict]:
        """Search interactions with filters.

        Returns:
            List of matching interaction dicts, newest first.
        """
        feedback_enum = None
        if feedback:
            try:
                feedback_enum = FeedbackType(feedback)
            except ValueError:
                pass

        records = self.interaction_history.search(
            user_id,
            session_id=session_id,
            model_used=model_used,
            feedback=feedback_enum,
            domain=domain,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
        )
        return [r.to_dict() for r in records]

    def get_interaction_count(self, user_id: str) -> int:
        """Return the number of interactions for a user."""
        return self.interaction_history.count(user_id)

    def clear_interaction_history(self, user_id: str) -> int:
        """Clear all interaction history for a user.

        Returns:
            Number of records removed.
        """
        return self.interaction_history.clear(user_id)

    def get_feedback_summary(self, user_id: str) -> dict[str, int]:
        """Aggregate feedback counts for a user.

        Returns:
            Dict mapping feedback type strings to counts.
        """
        return self.interaction_history.feedback_summary(user_id)

    def get_model_usage_stats(self, user_id: str) -> dict:
        """Compute model usage statistics for a user.

        Returns:
            ModelUsageStats dict.
        """
        stats = self.interaction_history.model_usage_stats(user_id)
        return stats.to_dict()

    def get_domain_distribution(self, user_id: str) -> dict[str, int]:
        """Count interactions per domain for a user.

        Returns:
            Dict mapping domain_id -> interaction count.
        """
        return self.interaction_history.domain_distribution(user_id)

    # ------------------------------------------------------------------ #
    # Preference Snapshots
    # ------------------------------------------------------------------ #

    def create_snapshot(self, user_id: str) -> PreferenceSnapshot:
        """Create a point-in-time snapshot of user preferences.

        Useful for auditing preference changes over time.

        Args:
            user_id: User identifier.

        Returns:
            PreferenceSnapshot with current merged preferences and scores.
        """
        profile = self.profile_store.get_required(user_id)
        merged = profile.merge_preferences()

        # Build confidence scores from preference_scores dict
        scores: dict[str, float] = {}
        for key in merged:
            if key in profile.preferences:
                scores[key] = 1.0  # Explicit = full confidence
            elif key in profile.preference_scores:
                scores[key] = profile.preference_scores[key]

        return PreferenceSnapshot(
            user_id=user_id,
            timestamp=datetime.now(),
            preferences=merged,
            interaction_count=profile.interaction_count,
            confidence_scores=scores,
        )

    # ------------------------------------------------------------------ #
    # Bulk Operations
    # ------------------------------------------------------------------ #

    def list_user_ids(self) -> list[str]:
        """Return all user IDs."""
        return self.profile_store.list_user_ids()

    def count_profiles(self) -> int:
        """Return total number of profiles."""
        return self.profile_store.count()

    def export_all_profiles(self) -> list[dict]:
        """Export all profiles as a list of dicts."""
        return self.profile_store.export_all()

    async def persist_all(self) -> int:
        """Persist all profiles and interaction histories to disk.

        Returns:
            Number of profiles persisted.
        """
        count = self.profile_store.count()
        for user_id in self.profile_store.list_user_ids():
            self.interaction_history.persist_user(user_id)
        logger.info("Persisted %d profiles and histories", count)
        return count

    # ------------------------------------------------------------------ #
    # Status & Introspection
    # ------------------------------------------------------------------ #

    def status(self) -> dict[str, Any]:
        """Return current status of the UserProfiles system.

        Returns:
            Dict with profile count, total interactions, and config info.
        """
        total_interactions = self.interaction_history.count_all()
        return {
            "profile_count": self.profile_store.count(),
            "total_interactions": total_interactions,
            "user_ids": self.profile_store.list_user_ids(),
            "min_evidence": self.preference_learner.min_evidence,
            "min_confidence": self.preference_learner.min_confidence,
            "history_max_per_user": self.interaction_history.max_per_user,
        }

    def __repr__(self) -> str:
        return (
            f"UserProfiles(profiles={self.profile_store.count()}, "
            f"interactions={self.interaction_history.count_all()})"
        )
