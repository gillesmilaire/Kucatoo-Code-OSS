"""
User Profiles (Phase 8) — User Personalization module.

Public API for user profile management, preference learning, and
interaction history tracking.

Usage::

    from model_harness.user_profiles import UserProfiles

    profiles = UserProfiles()
    await profiles.create_profile("user_1", display_name="Alice")
    await profiles.record_interaction("user_1", query="hello", response="Hi!")
    context = await profiles.get_system_prompt_context("user_1")
"""

from model_harness.user_profiles.dtos import (
    FeedbackType,
    PreferenceCategory,
    UserProfile,
    InteractionRecord,
    PreferenceUpdate,
    ModelUsageStats,
    PreferenceSnapshot,
    UserProfileError,
    UserNotFoundError,
    PreferenceValidationError,
)
from model_harness.user_profiles.profile_store import ProfileStore
from model_harness.user_profiles.interaction_history import InteractionHistory
from model_harness.user_profiles.preference_learner import PreferenceLearner
from model_harness.user_profiles.system import UserProfiles

__all__ = [
    # DTOs
    "FeedbackType",
    "PreferenceCategory",
    "UserProfile",
    "InteractionRecord",
    "PreferenceUpdate",
    "ModelUsageStats",
    "PreferenceSnapshot",
    # Errors
    "UserProfileError",
    "UserNotFoundError",
    "PreferenceValidationError",
    # Components
    "ProfileStore",
    "InteractionHistory",
    "PreferenceLearner",
    # Facade
    "UserProfiles",
]
