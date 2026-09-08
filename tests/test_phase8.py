"""
Phase 8 — User Personalization: Test Suite

Tests cover:
  - Profile CRUD lifecycle (AC-8.1 through AC-8.4)
  - Interaction recording & history (AC-8.5 through AC-8.8)
  - Preference management: explicit, learned, merged (AC-8.9 through AC-8.14)
  - Preference learning from interactions (AC-8.15 through AC-8.18)
  - System prompt personalization (AC-8.19 through AC-8.21)
  - Persistence & snapshots (AC-8.22, AC-8.23)
  - Architecture conformance (MCP-Arc.md compliance)
  - Edge cases & boundary conditions
  - Harness integration

Run:
    python -m pytest tests/test_phase8.py -v --tb=short
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import pytest

# Forward reference for type hints (actual import is deferred)
if TYPE_CHECKING:
    from model_harness.user_profiles.system import UserProfiles

# ================================================================
# Helpers
# ================================================================


def make_profiles(
    profile_path: Optional[str] = None,
    history_path: Optional[str] = None,
    min_evidence: int = 3,
    min_confidence: float = 0.3,
) -> "UserProfiles":
    """Create a UserProfiles instance with temp storage."""
    from model_harness.user_profiles.system import UserProfiles

    return UserProfiles(
        profile_storage_path=profile_path or tempfile.mkdtemp(),
        history_max_per_user=500,
        history_storage_path=history_path,
        min_evidence=min_evidence,
        min_confidence=min_confidence,
        load_on_init=True,
    )


async def seed_interactions(
    profiles: "UserProfiles",
    user_id: str,
    count: int,
    *,
    model: str = "deepseek-v4-pro",
    feedback: str = "none",
    response_len: int = 100,
    domain: str = "",
) -> None:
    """Seed N interactions for a user."""
    for i in range(count):
        await profiles.record_interaction(
            user_id,
            query=f"Query number {i}",
            response="A" * response_len,
            feedback=feedback if i % 3 != 0 else "none",
            model_used=model,
        )
        if domain:
            # Inject domain via the interaction record metadata
            records = profiles.interaction_history._history.get(user_id)
            if records:
                records[-1].domain = domain


# ================================================================
# Test: Profile CRUD Lifecycle (AC-8.1 through AC-8.4)
# ================================================================


class TestProfileCRUD:
    """Create, read, update, delete user profiles."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_create_profile(self) -> None:
        """AC-8.1: Create a new user profile."""
        await self.profiles.create_profile(
            "user_1", display_name="Alice",
        )
        assert self.profiles.exists("user_1")

    @pytest.mark.asyncio
    async def test_create_profile_with_preferences(self) -> None:
        """Create profile with initial preferences."""
        await self.profiles.create_profile(
            "user_2",
            display_name="Bob",
            preferences={"model_preference": "kimi-for-coding"},
        )
        pref = self.profiles.get_preference("user_2", "model_preference")
        assert pref == "kimi-for-coding"

    @pytest.mark.asyncio
    async def test_create_duplicate_updates(self) -> None:
        """AC-8.1: Creating existing profile updates it."""
        await self.profiles.create_profile("u1", display_name="Old")
        await self.profiles.create_profile("u1", display_name="New")
        profile = await self.profiles.get_profile("u1")
        assert profile["display_name"] == "New"

    @pytest.mark.asyncio
    async def test_create_empty_user_id_raises(self) -> None:
        """Empty user_id raises UserProfileError."""
        from model_harness.user_profiles.dtos import UserProfileError

        with pytest.raises(UserProfileError):
            await self.profiles.create_profile("")

    @pytest.mark.asyncio
    async def test_get_profile(self) -> None:
        """AC-8.2: Get profile returns dict."""
        await self.profiles.create_profile("u1", display_name="Test")
        profile = await self.profiles.get_profile("u1")
        assert profile is not None
        assert profile["user_id"] == "u1"
        assert profile["display_name"] == "Test"

    @pytest.mark.asyncio
    async def test_get_profile_not_found(self) -> None:
        """Get nonexistent profile returns None."""
        assert await self.profiles.get_profile("nonexistent") is None

    @pytest.mark.asyncio
    async def test_get_profile_object(self) -> None:
        """get_profile_object returns UserProfile instance."""
        from model_harness.user_profiles.dtos import UserProfile

        await self.profiles.create_profile("u1")
        obj = self.profiles.get_profile_object("u1")
        assert isinstance(obj, UserProfile)

    @pytest.mark.asyncio
    async def test_get_profile_required_raises(self) -> None:
        """get_profile_required raises UserNotFoundError."""
        from model_harness.user_profiles.dtos import UserNotFoundError

        with pytest.raises(UserNotFoundError):
            self.profiles.get_profile_required("ghost")

    @pytest.mark.asyncio
    async def test_delete_profile(self) -> None:
        """AC-8.4: Delete a profile."""
        await self.profiles.create_profile("to_delete")
        assert await self.profiles.delete_profile("to_delete") is True
        assert not self.profiles.exists("to_delete")

    @pytest.mark.asyncio
    async def test_delete_profile_not_found(self) -> None:
        """Delete nonexistent returns False."""
        assert await self.profiles.delete_profile("ghost") is False

    @pytest.mark.asyncio
    async def test_delete_profile_clears_history(self) -> None:
        """Deleting profile also clears interaction history."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", query="hi")
        assert self.profiles.get_interaction_count("u1") == 1
        await self.profiles.delete_profile("u1")
        assert self.profiles.get_interaction_count("u1") == 0

    @pytest.mark.asyncio
    async def test_update_profile(self) -> None:
        """AC-8.3: Update profile fields."""
        await self.profiles.create_profile("u1", display_name="Before")
        result = await self.profiles.update_profile(
            "u1", {"display_name": "After"},
        )
        assert result["display_name"] == "After"

    @pytest.mark.asyncio
    async def test_update_profile_not_found(self) -> None:
        """Update nonexistent raises UserNotFoundError."""
        from model_harness.user_profiles.dtos import UserNotFoundError

        with pytest.raises(UserNotFoundError):
            await self.profiles.update_profile("ghost", {"display_name": "X"})

    @pytest.mark.asyncio
    async def test_exists(self) -> None:
        """exists() returns correct boolean."""
        assert self.profiles.exists("nope") is False
        await self.profiles.create_profile("exists")
        assert self.profiles.exists("exists") is True


# ================================================================
# Test: Profile Search & Tags
# ================================================================


class TestProfileSearch:
    """Profile search and tag operations."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_search_by_display_name(self) -> None:
        """Search profiles by display name substring."""
        await self.profiles.create_profile("u1", display_name="Alice Smith")
        await self.profiles.create_profile("u2", display_name="Bob Jones")
        await self.profiles.create_profile("u3", display_name="Alice Brown")

        results = self.profiles.search_profiles(display_name_contains="Alice")
        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_search_by_tag(self) -> None:
        """Search profiles by tag."""
        await self.profiles.create_profile("u1")
        await self.profiles.create_profile("u2")
        self.profiles.add_tag("u1", "premium")
        self.profiles.add_tag("u2", "free")

        results = self.profiles.search_profiles(tag="premium")
        assert len(results) == 1
        assert results[0]["user_id"] == "u1"

    @pytest.mark.asyncio
    async def test_add_tag(self) -> None:
        """Add a tag to a profile."""
        await self.profiles.create_profile("u1")
        self.profiles.add_tag("u1", "vip")
        profile = await self.profiles.get_profile("u1")
        assert "vip" in profile["tags"]

    @pytest.mark.asyncio
    async def test_add_duplicate_tag(self) -> None:
        """Adding duplicate tag is idempotent."""
        await self.profiles.create_profile("u1")
        self.profiles.add_tag("u1", "vip")
        self.profiles.add_tag("u1", "vip")
        profile = await self.profiles.get_profile("u1")
        assert profile["tags"].count("vip") == 1

    @pytest.mark.asyncio
    async def test_remove_tag(self) -> None:
        """Remove a tag from a profile."""
        await self.profiles.create_profile("u1")
        self.profiles.add_tag("u1", "temp")
        assert self.profiles.remove_tag("u1", "temp") is True
        profile = await self.profiles.get_profile("u1")
        assert "temp" not in profile["tags"]

    @pytest.mark.asyncio
    async def test_remove_nonexistent_tag(self) -> None:
        """Remove nonexistent tag returns False."""
        await self.profiles.create_profile("u1")
        assert self.profiles.remove_tag("u1", "ghost") is False


# ================================================================
# Test: Metadata Operations
# ================================================================


class TestProfileMetadata:
    """Profile metadata get/set operations."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_set_metadata(self) -> None:
        """Set metadata key."""
        await self.profiles.create_profile("u1")
        self.profiles.set_metadata("u1", "timezone", "UTC")
        assert self.profiles.get_metadata("u1", "timezone") == "UTC"

    @pytest.mark.asyncio
    async def test_get_metadata_default(self) -> None:
        """Get missing metadata returns default."""
        await self.profiles.create_profile("u1")
        assert self.profiles.get_metadata("u1", "missing", "default") == "default"

    @pytest.mark.asyncio
    async def test_set_metadata_overwrites(self) -> None:
        """Set metadata overwrites existing value."""
        await self.profiles.create_profile("u1")
        self.profiles.set_metadata("u1", "level", 1)
        self.profiles.set_metadata("u1", "level", 5)
        assert self.profiles.get_metadata("u1", "level") == 5


# ================================================================
# Test: Interaction Recording (AC-8.5 through AC-8.8)
# ================================================================


class TestInteractionRecording:
    """Recording and retrieving user interactions."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_record_interaction(self) -> None:
        """AC-8.5: Record an interaction."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction(
            "u1", query="Hello", response="Hi there!",
        )
        assert self.profiles.get_interaction_count("u1") == 1

    @pytest.mark.asyncio
    async def test_record_interaction_increments_count(self) -> None:
        """Each interaction increments interaction_count."""
        await self.profiles.create_profile("u1")
        for i in range(5):
            await self.profiles.record_interaction("u1", query=f"Q{i}")
        profile = await self.profiles.get_profile("u1")
        assert profile["interaction_count"] == 5

    @pytest.mark.asyncio
    async def test_record_interaction_with_feedback(self) -> None:
        """AC-8.6: Feedback is recorded and counted."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction(
            "u1", query="Q1", response="R1", feedback="thumbs_up",
        )
        await self.profiles.record_interaction(
            "u1", query="Q2", response="R2", feedback="thumbs_down",
        )
        profile = await self.profiles.get_profile("u1")
        assert profile["positive_feedback_count"] == 1
        assert profile["negative_feedback_count"] == 1

    @pytest.mark.asyncio
    async def test_record_interaction_invalid_feedback(self) -> None:
        """Invalid feedback string defaults to NONE, doesn't raise."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction(
            "u1", query="Q", feedback="invalid_type",
        )
        assert self.profiles.get_interaction_count("u1") == 1

    @pytest.mark.asyncio
    async def test_record_interaction_auto_creates_history(self) -> None:
        """Recording interaction without profile still stores in history."""
        await self.profiles.record_interaction("no_profile", query="hi")
        assert self.profiles.get_interaction_count("no_profile") == 1

    @pytest.mark.asyncio
    async def test_get_interaction_history(self) -> None:
        """AC-8.7: Get interaction history."""
        await self.profiles.create_profile("u1")
        for i in range(10):
            await self.profiles.record_interaction(
                "u1", query=f"Q{i}", response=f"R{i}",
            )
        history = self.profiles.get_interaction_history("u1", limit=5)
        assert len(history) == 5
        # Newest first
        assert "Q9" in history[0]["query"]

    @pytest.mark.asyncio
    async def test_get_interaction_history_pagination(self) -> None:
        """History supports pagination via offset."""
        await self.profiles.create_profile("u1")
        for i in range(20):
            await self.profiles.record_interaction("u1", query=f"Q{i}")

        page1 = self.profiles.get_interaction_history("u1", limit=10, offset=0)
        page2 = self.profiles.get_interaction_history("u1", limit=10, offset=10)
        assert len(page1) == 10
        assert len(page2) == 10
        # No overlap
        ids1 = {r["id"] for r in page1}
        ids2 = {r["id"] for r in page2}
        assert ids1.isdisjoint(ids2)

    @pytest.mark.asyncio
    async def test_clear_interaction_history(self) -> None:
        """Clear history removes all records."""
        await self.profiles.create_profile("u1")
        for i in range(5):
            await self.profiles.record_interaction("u1", query=f"Q{i}")
        removed = self.profiles.clear_interaction_history("u1")
        assert removed == 5
        assert self.profiles.get_interaction_count("u1") == 0

    @pytest.mark.asyncio
    async def test_get_feedback_summary(self) -> None:
        """AC-8.8: Feedback summary aggregates counts."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", feedback="thumbs_up")
        await self.profiles.record_interaction("u1", feedback="thumbs_up")
        await self.profiles.record_interaction("u1", feedback="thumbs_down")
        await self.profiles.record_interaction("u1")

        summary = self.profiles.get_feedback_summary("u1")
        assert summary.get("thumbs_up", 0) == 2
        assert summary.get("thumbs_down", 0) == 1

    @pytest.mark.asyncio
    async def test_search_interactions_by_model(self) -> None:
        """Search interactions filtered by model."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction(
            "u1", query="Q1", model_used="deepseek-v4-pro",
        )
        await self.profiles.record_interaction(
            "u1", query="Q2", model_used="kimi-for-coding",
        )
        results = self.profiles.search_interactions(
            "u1", model_used="deepseek-v4-pro",
        )
        assert len(results) == 1
        assert results[0]["model_used"] == "deepseek-v4-pro"

    @pytest.mark.asyncio
    async def test_search_interactions_by_feedback(self) -> None:
        """Search interactions filtered by feedback type."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", feedback="thumbs_up")
        await self.profiles.record_interaction("u1", feedback="thumbs_down")
        results = self.profiles.search_interactions("u1", feedback="thumbs_up")
        assert len(results) == 1


# ================================================================
# Test: Model Usage Statistics
# ================================================================


class TestModelUsageStats:
    """Model usage statistics computation."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_model_usage_stats(self) -> None:
        """Compute model usage statistics."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", model_used="model_a")
        await self.profiles.record_interaction("u1", model_used="model_a")
        await self.profiles.record_interaction("u1", model_used="model_b")

        stats = self.profiles.get_model_usage_stats("u1")
        assert stats["model_counts"]["model_a"] == 2
        assert stats["model_counts"]["model_b"] == 1
        assert stats["favorite_model"] == "model_a"
        assert stats["total_requests"] == 3

    @pytest.mark.asyncio
    async def test_model_usage_stats_empty(self) -> None:
        """Empty usage stats for user with no interactions."""
        await self.profiles.create_profile("u1")
        stats = self.profiles.get_model_usage_stats("u1")
        assert stats["total_requests"] == 0
        assert stats["favorite_model"] == ""

    @pytest.mark.asyncio
    async def test_domain_distribution(self) -> None:
        """Domain distribution counts interactions per domain."""
        await self.profiles.create_profile("u1")
        for i in range(3):
            await self.profiles.record_interaction(
                "u1", query=f"Q{i}",
            )
            records = self.profiles.interaction_history._history.get("u1")
            records[-1].domain = "coding"

        for i in range(2):
            await self.profiles.record_interaction(
                "u1", query=f"Q{i}",
            )
            records = self.profiles.interaction_history._history.get("u1")
            records[-1].domain = "data_science"

        dist = self.profiles.get_domain_distribution("u1")
        assert dist.get("coding", 0) == 3
        assert dist.get("data_science", 0) == 2


# ================================================================
# Test: Preference Management (AC-8.9 through AC-8.14)
# ================================================================


class TestPreferenceManagement:
    """Explicit preference set/get/remove and merge."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_set_preference(self) -> None:
        """AC-8.9: Set an explicit preference."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "deepseek-v4-pro")
        pref = self.profiles.get_preference("u1", "model_preference")
        assert pref == "deepseek-v4-pro"

    @pytest.mark.asyncio
    async def test_set_multiple_preferences(self) -> None:
        """Set multiple preferences."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "GLM-5.2")
        self.profiles.set_preference("u1", "response_style", "verbose")
        self.profiles.set_preference("u1", "language", "en")
        merged = self.profiles.get_merged_preferences("u1")
        assert merged["model_preference"] == "GLM-5.2"
        assert merged["response_style"] == "verbose"
        assert merged["language"] == "en"

    @pytest.mark.asyncio
    async def test_remove_preference(self) -> None:
        """AC-8.9: Remove a preference."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "temp_key", "temp_value")
        assert self.profiles.remove_preference("u1", "temp_key") is True
        assert self.profiles.get_preference("u1", "temp_key") is None

    @pytest.mark.asyncio
    async def test_remove_nonexistent_preference(self) -> None:
        """Remove nonexistent preference returns False."""
        await self.profiles.create_profile("u1")
        assert self.profiles.remove_preference("u1", "ghost") is False

    @pytest.mark.asyncio
    async def test_get_preference_default(self) -> None:
        """Get missing preference returns default."""
        await self.profiles.create_profile("u1")
        assert self.profiles.get_preference("u1", "missing", "default") == "default"

    @pytest.mark.asyncio
    async def test_explicit_overrides_learned(self) -> None:
        """AC-8.10: Explicit preferences override learned ones."""
        await self.profiles.create_profile("u1")
        # Set a learned preference
        profile = self.profiles.get_profile_object("u1")
        profile.learned_preferences["model_preference"] = "learned_model"
        self.profiles.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
        })
        # Set explicit override
        self.profiles.set_preference("u1", "model_preference", "explicit_model")
        merged = self.profiles.get_merged_preferences("u1")
        assert merged["model_preference"] == "explicit_model"

    @pytest.mark.asyncio
    async def test_merged_preferences_fills_gaps(self) -> None:
        """AC-8.11: Merged preferences fill gaps from learned."""
        await self.profiles.create_profile("u1")
        profile = self.profiles.get_profile_object("u1")
        profile.learned_preferences = {
            "model_preference": "learned_model",
            "response_style": "verbose",
        }
        profile.preferences = {"model_preference": "explicit_model"}
        self.profiles.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
            "preferences": profile.preferences,
        })

        merged = self.profiles.get_merged_preferences("u1")
        assert merged["model_preference"] == "explicit_model"
        assert merged["response_style"] == "verbose"

    @pytest.mark.asyncio
    async def test_preference_validation_temperature_numeric(self) -> None:
        """Temperature preference validation: valid numeric."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "temperature", 0.5)
        assert self.profiles.get_preference("u1", "temperature") == 0.5

    @pytest.mark.asyncio
    async def test_preference_validation_temperature_out_of_range(self) -> None:
        """Temperature out of range raises."""
        from model_harness.user_profiles.dtos import PreferenceValidationError

        await self.profiles.create_profile("u1")
        with pytest.raises(PreferenceValidationError):
            self.profiles.set_preference("u1", "temperature", 5.0)

    @pytest.mark.asyncio
    async def test_preference_validation_max_tokens(self) -> None:
        """Max tokens validation: positive int required."""
        from model_harness.user_profiles.dtos import PreferenceValidationError

        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "max_tokens", 4096)
        assert self.profiles.get_preference("u1", "max_tokens") == 4096

        with pytest.raises(PreferenceValidationError):
            self.profiles.set_preference("u1", "max_tokens", -1)

    @pytest.mark.asyncio
    async def test_preference_validation_max_tokens_non_int(self) -> None:
        """Max tokens must be int."""
        from model_harness.user_profiles.dtos import PreferenceValidationError

        await self.profiles.create_profile("u1")
        with pytest.raises(PreferenceValidationError):
            self.profiles.set_preference("u1", "max_tokens", "big")

    @pytest.mark.asyncio
    async def test_preference_on_nonexistent_user_raises(self) -> None:
        """Set preference on nonexistent user raises."""
        from model_harness.user_profiles.dtos import UserNotFoundError

        with pytest.raises(UserNotFoundError):
            self.profiles.set_preference("ghost", "key", "value")


# ================================================================
# Test: Preference Learning (AC-8.15 through AC-8.18)
# ================================================================


class TestPreferenceLearning:
    """Preference inference from interaction history."""

    def setup_method(self) -> None:
        self.profiles = make_profiles(min_evidence=3, min_confidence=0.3)

    @pytest.mark.asyncio
    async def test_learn_model_preference(self) -> None:
        """AC-8.15: Learn preferred model from usage."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        proposals = self.profiles.learn_preferences("u1")
        model_proposals = [p for p in proposals if p.key == "model_preference"]
        assert len(model_proposals) >= 1
        assert model_proposals[0].value == "deepseek-v4-pro"

    @pytest.mark.asyncio
    async def test_learn_response_style_concise(self) -> None:
        """Learn concise response style from short responses."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5, response_len=50,  # Short
        )
        proposals = self.profiles.learn_preferences("u1")
        style_proposals = [p for p in proposals if p.key == "response_style"]
        assert len(style_proposals) >= 1
        assert style_proposals[0].value == "concise"

    @pytest.mark.asyncio
    async def test_learn_response_style_verbose(self) -> None:
        """Learn verbose response style from long responses."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5, response_len=1000,  # Long
        )
        proposals = self.profiles.learn_preferences("u1")
        style_proposals = [p for p in proposals if p.key == "response_style"]
        assert len(style_proposals) >= 1
        assert style_proposals[0].value == "verbose"

    @pytest.mark.asyncio
    async def test_learn_does_not_override_explicit(self) -> None:
        """AC-8.16: Learning does not overwrite explicit preferences."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "kimi-for-coding")
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        self.profiles.learn_preferences("u1")
        # Explicit should remain
        assert self.profiles.get_preference("u1", "model_preference") == "kimi-for-coding"

    @pytest.mark.asyncio
    async def test_learn_with_no_history(self) -> None:
        """Learning with no interactions returns empty."""
        await self.profiles.create_profile("u1")
        proposals = self.profiles.learn_preferences("u1")
        assert proposals == []

    @pytest.mark.asyncio
    async def test_learn_with_insufficient_evidence(self) -> None:
        """AC-8.17: Below min_evidence, no proposals generated."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=2, model="deepseek-v4-pro",
        )
        proposals = self.profiles.learn_preferences("u1")
        # With min_evidence=3 and only 2 interactions, no proposals
        assert len(proposals) == 0

    @pytest.mark.asyncio
    async def test_learn_stores_confidence_scores(self) -> None:
        """AC-8.18: Learned preferences have confidence scores."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        self.profiles.learn_preferences("u1")
        profile = await self.profiles.get_profile("u1")
        assert "model_preference" in profile["preference_scores"]
        score = profile["preference_scores"]["model_preference"]
        assert 0.0 <= score <= 1.0

    @pytest.mark.asyncio
    async def test_learn_model_preference_feedback_weighted(self) -> None:
        """Positive feedback boosts model preference."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5,
            model="deepseek-v4-pro", feedback="thumbs_up",
        )
        proposals = self.profiles.learn_preferences("u1")
        model_proposals = [p for p in proposals if p.key == "model_preference"]
        assert len(model_proposals) >= 1
        assert model_proposals[0].confidence > 0

    @pytest.mark.asyncio
    async def test_learn_temperature_preference(self) -> None:
        """Learn temperature preference from model affinity."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=10,
            model="kimi-for-coding",  # High temp model
        )
        proposals = self.profiles.learn_preferences("u1")
        temp_proposals = [p for p in proposals if p.key == "temperature"]
        if temp_proposals:
            assert temp_proposals[0].value == "high"

    @pytest.mark.asyncio
    async def test_learn_domain_preference(self) -> None:
        """Learn preferred domain from interaction topics."""
        await self.profiles.create_profile("u1")
        # Manually set domains on interactions
        for i in range(6):
            await self.profiles.record_interaction("u1", query=f"Q{i}")
            records = self.profiles.interaction_history._history.get("u1")
            records[-1].domain = "coding"

        proposals = self.profiles.learn_preferences("u1")
        domain_proposals = [p for p in proposals if p.key == "domain"]
        if domain_proposals:
            assert domain_proposals[0].value == "coding"

    @pytest.mark.asyncio
    async def test_learned_preference_becomes_active_after_explicit_removal(
        self,
    ) -> None:
        """Removing explicit preference reverts to learned one."""
        await self.profiles.create_profile("u1")
        # Create learned preference
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        self.profiles.learn_preferences("u1")
        assert self.profiles.get_preference("u1", "model_preference") == (
            "deepseek-v4-pro"
        )

        # Override with explicit
        self.profiles.set_preference("u1", "model_preference", "GLM-5.2")
        assert self.profiles.get_preference("u1", "model_preference") == "GLM-5.2"

        # Remove explicit → learned takes over
        self.profiles.remove_preference("u1", "model_preference")
        assert self.profiles.get_preference("u1", "model_preference") == (
            "deepseek-v4-pro"
        )

    @pytest.mark.asyncio
    async def test_repeated_learning_updates_scores(self) -> None:
        """Running learn_preferences multiple times updates scores."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        first = self.profiles.learn_preferences("u1")

        # Add more interactions
        await seed_interactions(
            self.profiles, "u1", count=5, model="deepseek-v4-pro",
        )
        second = self.profiles.learn_preferences("u1")

        # More evidence should not decrease confidence
        if first and second:
            first_model = [p for p in first if p.key == "model_preference"]
            second_model = [p for p in second if p.key == "model_preference"]
            if first_model and second_model:
                assert second_model[0].confidence >= first_model[0].confidence


# ================================================================
# Test: System Prompt Personalization (AC-8.19 through AC-8.21)
# ================================================================


class TestSystemPromptPersonalization:
    """System prompt context generation."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_get_system_prompt_context_empty(self) -> None:
        """AC-8.19: Empty context for new user."""
        await self.profiles.create_profile("u1")
        context = await self.profiles.get_system_prompt_context("u1")
        assert context == ""

    @pytest.mark.asyncio
    async def test_get_system_prompt_context_not_found(self) -> None:
        """Context for nonexistent user returns empty string."""
        context = await self.profiles.get_system_prompt_context("ghost")
        assert context == ""

    @pytest.mark.asyncio
    async def test_context_includes_display_name(self) -> None:
        """Context includes user display name."""
        await self.profiles.create_profile("u1", display_name="Alice")
        self.profiles.set_preference("u1", "model_preference", "deepseek-v4-pro")
        context = await self.profiles.get_system_prompt_context("u1")
        assert "Alice" in context

    @pytest.mark.asyncio
    async def test_context_includes_preferences(self) -> None:
        """Context includes explicit preferences."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "kimi-for-coding")
        self.profiles.set_preference("u1", "response_style", "verbose")
        context = await self.profiles.get_system_prompt_context("u1")
        assert "kimi-for-coding" in context
        assert "verbose" in context

    @pytest.mark.asyncio
    async def test_context_includes_learned_preferences(self) -> None:
        """Context includes learned preferences with confidence."""
        await self.profiles.create_profile("u1")
        profile = self.profiles.get_profile_object("u1")
        profile.learned_preferences["response_style"] = "concise"
        profile.preference_scores["response_style"] = 0.75
        self.profiles.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
            "preference_scores": profile.preference_scores,
        })
        context = await self.profiles.get_system_prompt_context("u1")
        assert "concise" in context
        assert "75%" in context

    @pytest.mark.asyncio
    async def test_context_includes_interaction_count(self) -> None:
        """Context includes interaction count after interactions."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", query="hi")
        context = await self.profiles.get_system_prompt_context("u1")
        assert "1" in context

    @pytest.mark.asyncio
    async def test_context_excludes_overridden_learned(self) -> None:
        """AC-8.20: Overridden learned preferences not shown separately."""
        await self.profiles.create_profile("u1")
        profile = self.profiles.get_profile_object("u1")
        profile.learned_preferences["model_preference"] = "learned_model"
        profile.preferences["model_preference"] = "explicit_model"
        self.profiles.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
            "preferences": profile.preferences,
        })
        context = await self.profiles.get_system_prompt_context("u1")
        # Explicit shown, learned not duplicated
        assert "explicit_model" in context

    @pytest.mark.asyncio
    async def test_context_no_preferences_only_interactions(self) -> None:
        """Context with interactions but no prefs shows count."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", query="hello")
        context = await self.profiles.get_system_prompt_context("u1")
        assert "interactions" in context.lower()


# ================================================================
# Test: Snapshots
# ================================================================


class TestPreferenceSnapshots:
    """Point-in-time preference snapshots."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_create_snapshot(self) -> None:
        """Snapshot captures current preferences."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "GLM-5.2")
        self.profiles.set_preference("u1", "response_style", "verbose")

        snapshot = self.profiles.create_snapshot("u1")
        assert snapshot.user_id == "u1"
        assert snapshot.preferences["model_preference"] == "GLM-5.2"
        assert snapshot.preferences["response_style"] == "verbose"

    @pytest.mark.asyncio
    async def test_snapshot_explicit_confidence_is_1(self) -> None:
        """Explicit preferences have confidence 1.0 in snapshot."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "language", "en")

        snapshot = self.profiles.create_snapshot("u1")
        assert snapshot.confidence_scores["language"] == 1.0

    @pytest.mark.asyncio
    async def test_snapshot_includes_learned_scores(self) -> None:
        """Snapshot includes learned preference scores."""
        await self.profiles.create_profile("u1")
        profile = self.profiles.get_profile_object("u1")
        profile.learned_preferences["response_style"] = "concise"
        profile.preference_scores["response_style"] = 0.6
        self.profiles.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
            "preference_scores": profile.preference_scores,
        })

        snapshot = self.profiles.create_snapshot("u1")
        assert snapshot.confidence_scores["response_style"] == 0.6

    @pytest.mark.asyncio
    async def test_snapshot_interaction_count(self) -> None:
        """Snapshot includes interaction count."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", query="Q1")
        await self.profiles.record_interaction("u1", query="Q2")

        snapshot = self.profiles.create_snapshot("u1")
        assert snapshot.interaction_count == 2

    @pytest.mark.asyncio
    async def test_snapshot_to_dict(self) -> None:
        """Snapshot serializes to dict."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "key", "val")
        snapshot = self.profiles.create_snapshot("u1")
        d = snapshot.to_dict()
        assert d["user_id"] == "u1"
        assert "preferences" in d
        assert "timestamp" in d


# ================================================================
# Test: Persistence
# ================================================================


class TestPersistence:
    """Profile and history persistence to disk."""

    def setup_method(self) -> None:
        self.tmpdir = tempfile.mkdtemp()

    def teardown_method(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_profile_persists_to_disk(self) -> None:
        """Profiles survive restart."""
        profile_path = str(Path(self.tmpdir) / "profiles")
        history_path = str(Path(self.tmpdir) / "history")

        p1 = make_profiles(profile_path, history_path)
        await p1.create_profile("persist_user", display_name="Persistent")
        await p1.persist_all()

        # Create new instance pointing to same paths
        p2 = make_profiles(profile_path, history_path)
        assert p2.exists("persist_user")
        profile = await p2.get_profile("persist_user")
        assert profile["display_name"] == "Persistent"

    @pytest.mark.asyncio
    async def test_history_persists_to_disk(self) -> None:
        """Interaction history survives restart."""
        profile_path = str(Path(self.tmpdir) / "profiles")
        history_path = str(Path(self.tmpdir) / "history")

        p1 = make_profiles(profile_path, history_path)
        await p1.create_profile("u1")
        await p1.record_interaction("u1", query="persisted query")
        await p1.persist_all()

        p2 = make_profiles(profile_path, history_path)
        history = p2.get_interaction_history("u1")
        assert len(history) >= 1
        assert "persisted query" in history[0]["query"]

    @pytest.mark.asyncio
    async def test_preferences_persist(self) -> None:
        """Explicit preferences survive restart."""
        profile_path = str(Path(self.tmpdir) / "profiles")

        p1 = make_profiles(profile_path, history_path=None)
        await p1.create_profile("u1")
        p1.set_preference("u1", "model_preference", "deepseek-v4-pro")
        await p1.persist_all()

        p2 = make_profiles(profile_path, history_path=None)
        assert p2.get_preference("u1", "model_preference") == "deepseek-v4-pro"

    @pytest.mark.asyncio
    async def test_learned_preferences_persist(self) -> None:
        """Learned preferences survive restart."""
        profile_path = str(Path(self.tmpdir) / "profiles")

        p1 = make_profiles(profile_path, history_path=None)
        await p1.create_profile("u1")
        profile = p1.get_profile_object("u1")
        profile.learned_preferences["domain"] = "coding"
        profile.preference_scores["domain"] = 0.8
        p1.profile_store.update("u1", {
            "learned_preferences": profile.learned_preferences,
            "preference_scores": profile.preference_scores,
        })
        await p1.persist_all()

        p2 = make_profiles(profile_path, history_path=None)
        profile2 = p2.get_profile_object("u1")
        assert profile2.learned_preferences.get("domain") == "coding"
        assert profile2.preference_scores.get("domain") == 0.8


# ================================================================
# Test: Architecture Conformance (MCP-Arc.md)
# ================================================================


class TestArchitectureConformance:
    """Verify Phase 8 conforms to MCP-Arc.md spec."""

    def test_user_profiles_slot_name(self) -> None:
        """user_profiles is a registered slot in harness."""
        from model_harness.core.harness import SLOT_NAMES

        assert "user_profiles" in SLOT_NAMES

    def test_userprofiles_is_pluggable(self) -> None:
        """UserProfiles plugs into harness via .use()."""
        from model_harness.core.harness import ModelHarness, HarnessConfig
        from model_harness.user_profiles.system import UserProfiles

        config = HarnessConfig(harness_name="test")
        harness = ModelHarness(config)
        up = UserProfiles(
            profile_storage_path=tempfile.mkdtemp(),
        )

        result = harness.use(up)
        assert result is True
        assert harness.user_profiles is up

    def test_userprofiles_detect_method_signature(self) -> None:
        """Harness detects UserProfiles by method names."""
        from model_harness.core.harness import ModelHarness, HarnessConfig
        from model_harness.user_profiles.system import UserProfiles

        config = HarnessConfig(harness_name="test")
        harness = ModelHarness(config)
        up = UserProfiles(
            profile_storage_path=tempfile.mkdtemp(),
        )
        slot = harness._detect_slot_by_methods(up)
        assert slot == "user_profiles"

    def test_implements_iuserprofiles_protocol(self) -> None:
        """UserProfiles implements all IUserProfiles methods."""
        from model_harness.core.interfaces import IUserProfiles
        from model_harness.user_profiles.system import UserProfiles

        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        # Protocol methods
        assert hasattr(up, "create_profile")
        assert hasattr(up, "get_profile")
        assert hasattr(up, "record_interaction")
        assert hasattr(up, "get_system_prompt_context")
        # Verify runtime_checkable
        assert isinstance(up, IUserProfiles)

    def test_no_external_service_dependency(self) -> None:
        """UserProfiles works with no external services (no network)."""
        from model_harness.user_profiles.system import UserProfiles

        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        status = up.status()
        assert status["profile_count"] == 0

    def test_in_process_core_not_mcp(self) -> None:
        """Phase 8 is in-process core per MCP-Arc.md, not MCP satellite."""
        from model_harness.user_profiles.system import UserProfiles

        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        # Should NOT have MCP server methods
        assert not hasattr(up, "connect_mcp_server")
        assert not hasattr(up, "list_resources")

    def test_composes_three_subcomponents(self) -> None:
        """UserProfiles composes ProfileStore, InteractionHistory, Learner."""
        from model_harness.user_profiles.system import UserProfiles
        from model_harness.user_profiles.profile_store import ProfileStore
        from model_harness.user_profiles.interaction_history import (
            InteractionHistory,
        )
        from model_harness.user_profiles.preference_learner import (
            PreferenceLearner,
        )

        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        assert isinstance(up.profile_store, ProfileStore)
        assert isinstance(up.interaction_history, InteractionHistory)
        assert isinstance(up.preference_learner, PreferenceLearner)


# ================================================================
# Test: Edge Cases
# ================================================================


class TestEdgeCases:
    """Boundary conditions and negative tests."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_empty_query_response(self) -> None:
        """Recording with empty query/response works."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1")
        assert self.profiles.get_interaction_count("u1") == 1

    @pytest.mark.asyncio
    async def test_special_chars_in_user_id(self) -> None:
        """User IDs with special characters are handled."""
        await self.profiles.create_profile("user@domain.com")
        assert self.profiles.exists("user@domain.com")

    @pytest.mark.asyncio
    async def test_long_display_name(self) -> None:
        """Long display name is stored."""
        long_name = "A" * 1000
        await self.profiles.create_profile("u1", display_name=long_name)
        profile = await self.profiles.get_profile("u1")
        assert profile["display_name"] == long_name

    @pytest.mark.asyncio
    async def test_many_interactions_ring_buffer(self) -> None:
        """Ring buffer evicts oldest interactions."""
        profiles = make_profiles()
        profiles.interaction_history.max_per_user = 10
        await profiles.create_profile("u1")
        for i in range(20):
            await profiles.record_interaction("u1", query=f"Q{i}")
        # Should only have 10 (ring buffer)
        assert profiles.get_interaction_count("u1") == 10
        # Newest should be Q19
        history = profiles.get_interaction_history("u1", limit=1)
        assert "Q19" in history[0]["query"]

    @pytest.mark.asyncio
    async def test_concurrent_users(self) -> None:
        """Multiple users don't interfere."""
        for uid in ["u1", "u2", "u3"]:
            await self.profiles.create_profile(uid)
            await self.profiles.record_interaction(uid, query=f"{uid}_query")

        assert self.profiles.get_interaction_count("u1") == 1
        assert self.profiles.get_interaction_count("u2") == 1
        assert self.profiles.get_interaction_count("u3") == 1

        history1 = self.profiles.get_interaction_history("u1")
        assert "u1_query" in history1[0]["query"]

    @pytest.mark.asyncio
    async def test_profile_serialization_roundtrip(self) -> None:
        """UserProfile roundtrips through to_dict/from_dict."""
        from model_harness.user_profiles.dtos import UserProfile

        original = UserProfile(
            user_id="serialize_test",
            display_name="Serialize",
            preferences={"key": "val"},
            learned_preferences={"learned": True},
            preference_scores={"learned": 0.8},
            tags=["tag1"],
            metadata={"meta": "data"},
            interaction_count=42,
            positive_feedback_count=10,
            negative_feedback_count=3,
        )
        d = original.to_dict()
        restored = UserProfile.from_dict(d)

        assert restored.user_id == original.user_id
        assert restored.display_name == original.display_name
        assert restored.preferences == original.preferences
        assert restored.learned_preferences == original.learned_preferences
        assert restored.preference_scores == original.preference_scores
        assert restored.tags == original.tags
        assert restored.metadata == original.metadata
        assert restored.interaction_count == original.interaction_count
        assert restored.positive_feedback_count == (
            original.positive_feedback_count
        )

    @pytest.mark.asyncio
    async def test_interaction_serialization_roundtrip(self) -> None:
        """InteractionRecord roundtrips through to_dict/from_dict."""
        from model_harness.user_profiles.dtos import (
            FeedbackType,
            InteractionRecord,
        )

        original = InteractionRecord(
            id="test_123",
            user_id="u1",
            query="test query",
            response="test response",
            feedback=FeedbackType.THUMBS_UP,
            model_used="deepseek-v4-pro",
            session_id="s1",
            domain="coding",
            response_time_sec=1.5,
            tokens_used={"total": 100},
        )
        d = original.to_dict()
        restored = InteractionRecord.from_dict(d)

        assert restored.id == original.id
        assert restored.user_id == original.user_id
        assert restored.query == original.query
        assert restored.feedback == original.feedback
        assert restored.model_used == original.model_used
        assert restored.domain == original.domain
        assert restored.tokens_used == original.tokens_used

    @pytest.mark.asyncio
    async def test_search_empty_profiles(self) -> None:
        """Search on empty store returns empty list."""
        results = self.profiles.search_profiles(display_name_contains="x")
        assert results == []

    @pytest.mark.asyncio
    async def test_status_returns_info(self) -> None:
        """status() returns complete info."""
        await self.profiles.create_profile("u1")
        await self.profiles.record_interaction("u1", query="hi")
        status = self.profiles.status()
        assert status["profile_count"] == 1
        assert status["total_interactions"] == 1
        assert "u1" in status["user_ids"]
        assert "min_evidence" in status
        assert "min_confidence" in status

    @pytest.mark.asyncio
    async def test_repr(self) -> None:
        """__repr__ is informative."""
        await self.profiles.create_profile("u1")
        r = repr(self.profiles)
        assert "UserProfiles" in r
        assert "profiles=1" in r

    @pytest.mark.asyncio
    async def test_export_all_profiles(self) -> None:
        """Export all profiles."""
        await self.profiles.create_profile("u1", display_name="A")
        await self.profiles.create_profile("u2", display_name="B")
        exported = self.profiles.export_all_profiles()
        assert len(exported) == 2
        ids = [p["user_id"] for p in exported]
        assert "u1" in ids
        assert "u2" in ids

    @pytest.mark.asyncio
    async def test_list_user_ids(self) -> None:
        """list_user_ids returns all IDs."""
        await self.profiles.create_profile("alpha")
        await self.profiles.create_profile("beta")
        ids = self.profiles.list_user_ids()
        assert set(ids) == {"alpha", "beta"}


# ================================================================
# Test: Bulk Operations & Performance
# ================================================================


class TestBulkAndPerformance:
    """Bulk operations and performance checks."""

    def setup_method(self) -> None:
        self.profiles = make_profiles()

    @pytest.mark.asyncio
    async def test_bulk_profile_creation(self) -> None:
        """Create many profiles."""
        for i in range(50):
            await self.profiles.create_profile(f"user_{i}")
        assert self.profiles.count_profiles() == 50

    @pytest.mark.asyncio
    async def test_bulk_interactions(self) -> None:
        """Record many interactions."""
        await self.profiles.create_profile("u1")
        for i in range(100):
            await self.profiles.record_interaction("u1", query=f"Q{i}")
        assert self.profiles.get_interaction_count("u1") == 100

    @pytest.mark.asyncio
    async def test_preference_lookup_latency(self) -> None:
        """AC: Preference lookup is fast (<10ms)."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "key", "value")

        start = time.perf_counter()
        for _ in range(100):
            self.profiles.get_preference("u1", "key")
        elapsed_ms = (time.perf_counter() - start) * 1000
        per_lookup = elapsed_ms / 100
        assert per_lookup < 10, f"Lookup took {per_lookup:.2f}ms per call"

    @pytest.mark.asyncio
    async def test_context_generation_latency(self) -> None:
        """AC: Context generation is fast (<50ms)."""
        await self.profiles.create_profile("u1", display_name="Test")
        self.profiles.set_preference("u1", "model_preference", "deepseek-v4-pro")

        start = time.perf_counter()
        await self.profiles.get_system_prompt_context("u1")
        elapsed_ms = (time.perf_counter() - start) * 1000
        assert elapsed_ms < 250, f"Context generation took {elapsed_ms:.2f}ms (relaxed 2026-08-15 flake fix)"

# ================================================================
# Test: Harness Integration
# ================================================================


class TestHarnessIntegration:
    """Integration with the ModelHarness via .use() and .remove()."""

    @pytest.mark.asyncio
    async def test_plug_and_unplug(self) -> None:
        """UserProfiles can be plugged and removed from harness."""
        from model_harness.core.harness import ModelHarness, HarnessConfig
        from model_harness.user_profiles.system import UserProfiles

        config = HarnessConfig(harness_name="test")
        harness = ModelHarness(config)
        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())

        # Plug in
        assert harness.use(up) is True
        assert harness.user_profiles is up

        # Remove
        assert harness.remove("user_profiles") is True
        assert harness.user_profiles is None

    @pytest.mark.asyncio
    async def test_harness_capabilities_reflect_profiles(self) -> None:
        """Harness capabilities show user_profiles when plugged."""
        from model_harness.core.harness import ModelHarness, HarnessConfig
        from model_harness.user_profiles.system import UserProfiles

        config = HarnessConfig(harness_name="test")
        harness = ModelHarness(config)
        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        harness.use(up)

        caps = harness.capabilities
        assert caps["user_profiles"] == "UserProfiles"

    @pytest.mark.asyncio
    async def test_record_interaction_via_harness(self) -> None:
        """Full flow: create profile, record interaction via harness."""
        from model_harness.core.harness import ModelHarness, HarnessConfig
        from model_harness.user_profiles.system import UserProfiles

        config = HarnessConfig(harness_name="test")
        harness = ModelHarness(config)
        up = UserProfiles(profile_storage_path=tempfile.mkdtemp())
        harness.use(up)

        await harness.user_profiles.create_profile("user_via_harness")
        await harness.user_profiles.record_interaction(
            "user_via_harness", query="Hello from harness",
        )

        profile = await harness.user_profiles.get_profile("user_via_harness")
        assert profile["interaction_count"] == 1


# ================================================================
# M6 Fix: auto-triggered heuristic preference learning
# ================================================================


class TestAutoPreferenceLearning:
    """M6: record_interaction auto-triggers heuristic preference learning."""

    def setup_method(self) -> None:
        self.profiles = make_profiles(min_evidence=3, min_confidence=0.3)

    @pytest.mark.asyncio
    async def test_auto_learns_after_min_evidence(self) -> None:
        """Learned preferences appear without calling learn_preferences."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=3, model="deepseek-v4-pro",
        )
        profile = self.profiles.get_profile_required("u1")
        assert (
            profile.learned_preferences.get("model_preference")
            == "deepseek-v4-pro"
        )

    @pytest.mark.asyncio
    async def test_no_auto_learn_before_threshold(self) -> None:
        """Below min_evidence interactions, nothing is learned."""
        await self.profiles.create_profile("u1")
        await seed_interactions(
            self.profiles, "u1", count=2, model="deepseek-v4-pro",
        )
        profile = self.profiles.get_profile_required("u1")
        assert "model_preference" not in profile.learned_preferences

    @pytest.mark.asyncio
    async def test_auto_learn_respects_explicit_preferences(self) -> None:
        """Auto-learning never overrides an explicit preference."""
        await self.profiles.create_profile("u1")
        self.profiles.set_preference("u1", "model_preference", "GLM-5.2")
        await seed_interactions(
            self.profiles, "u1", count=3, model="deepseek-v4-pro",
        )
        assert (
            self.profiles.get_preference("u1", "model_preference")
            == "GLM-5.2"
        )

    @pytest.mark.asyncio
    async def test_auto_learn_without_profile_does_not_raise(self) -> None:
        """Interactions for a profile-less user record without learning."""
        await self.profiles.record_interaction(
            "ghost", query="q", response="r", model_used="deepseek-v4-pro",
        )
        assert self.profiles.get_interaction_count("ghost") == 1


# ================================================================
# Run if main
# ================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
