"""
Data Transfer Objects (DTOs) for User Personalization (Phase 8).

Defines the core data structures used across profile management,
interaction tracking, and preference learning.

Error Hierarchy:
  HarnessError (Phase 0)
    └─ UserProfileError (H8)
        ├─ UserNotFoundError
        └─ PreferenceValidationError
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional
from typing import Any
from model_harness.core.interfaces import HarnessError


# ================================================================
# Enums
# ================================================================

class FeedbackType(str, Enum):
    """Types of feedback a user can provide."""

    THUMBS_UP = "thumbs_up"
    THUMBS_DOWN = "thumbs_down"
    EXPLICIT_POSITIVE = "explicit_positive"
    EXPLICIT_NEGATIVE = "explicit_negative"
    IMPLICIT_POSITIVE = "implicit_positive"
    IMPLICIT_NEGATIVE = "implicit_negative"
    NONE = "none"


class PreferenceCategory(str, Enum):
    """Categories of user preferences.

    These are the dimensions along which a user can have learned
    or explicit preferences.
    """

    MODEL_PREFERENCE = "model_preference"        # Preferred model ID
    TEMPERATURE = "temperature"                   # Preferred temperature
    RESPONSE_STYLE = "response_style"             # verbose, concise, etc.
    CODE_STYLE = "code_style"                     # Code formatting prefs
    LANGUAGE = "language"                          # Preferred output language
    DOMAIN = "domain"                             # Primary domain of interest
    MAX_TOKENS = "max_tokens"                     # Preferred max tokens
    CUSTOM = "custom"                             # Free-form custom prefs


# ================================================================
# Error Hierarchy
# ================================================================

class UserProfileError(HarnessError):
    """Base error for user-profile exceptions."""

    def __init__(self, code: str, message: str, user_id: str = ""):
        self.user_id = user_id
        super().__init__(code, message, phase="H8")


class UserNotFoundError(UserProfileError):
    """Raised when a user profile is not found."""

    def __init__(self, user_id: str):
        super().__init__(
            code="USER_NOT_FOUND",
            message=f"User profile '{user_id}' not found",
            user_id=user_id,
        )


class PreferenceValidationError(UserProfileError):
    """Raised when a preference value fails validation."""

    def __init__(self, user_id: str, key: str, message: str):
        self.key = key
        super().__init__(
            code="PREFERENCE_VALIDATION_ERROR",
            message=f"Invalid preference '{key}' for user '{user_id}': {message}",
            user_id=user_id,
        )


# ================================================================
# Core DTOs
# ================================================================

@dataclass
class UserProfile:
    """A user profile with explicit preferences and metadata.

    Attributes:
        user_id: Unique user identifier.
        display_name: Human-readable name.
        created_at: Profile creation timestamp.
        updated_at: Last modification timestamp.
        preferences: Explicit user preferences (key -> value).
        learned_preferences: Preferences inferred from interactions.
        preference_scores: Confidence scores for learned preferences.
        tags: Free-form tags for categorization.
        metadata: Free-form metadata.
        interaction_count: Total interactions recorded.
        positive_feedback_count: Number of positive feedback signals.
        negative_feedback_count: Number of negative feedback signals.
    """

    user_id: str
    display_name: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    preferences: dict = field(default_factory=dict)
    learned_preferences: dict = field(default_factory=dict)
    preference_scores: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    interaction_count: int = 0
    positive_feedback_count: int = 0
    negative_feedback_count: int = 0

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "preferences": dict(self.preferences),
            "learned_preferences": dict(self.learned_preferences),
            "preference_scores": dict(self.preference_scores),
            "tags": list(self.tags),
            "metadata": dict(self.metadata),
            "interaction_count": self.interaction_count,
            "positive_feedback_count": self.positive_feedback_count,
            "negative_feedback_count": self.negative_feedback_count,
        }

    @classmethod
    def from_dict(cls, d: dict) -> UserProfile:
        """Deserialize from dict."""
        created = d.get("created_at")
        updated = d.get("updated_at")
        if isinstance(created, str):
            try:
                created = datetime.fromisoformat(created)
            except (ValueError, TypeError):
                created = datetime.now()
        if isinstance(updated, str):
            try:
                updated = datetime.fromisoformat(updated)
            except (ValueError, TypeError):
                updated = datetime.now()

        return cls(
            user_id=d.get("user_id", ""),
            display_name=d.get("display_name", ""),
            created_at=created if isinstance(created, datetime) else datetime.now(),
            updated_at=updated if isinstance(updated, datetime) else datetime.now(),
            preferences=d.get("preferences", {}),
            learned_preferences=d.get("learned_preferences", {}),
            preference_scores=d.get("preference_scores", {}),
            tags=d.get("tags", []),
            metadata=d.get("metadata", {}),
            interaction_count=d.get("interaction_count", 0),
            positive_feedback_count=d.get("positive_feedback_count", 0),
            negative_feedback_count=d.get("negative_feedback_count", 0),
        )

    def merge_preferences(self) -> dict:
        """Return explicit preferences merged with learned ones.

        Explicit preferences take priority over learned ones.
        Learned preferences are only used when no explicit override exists.

        Returns:
            Merged preference dict.
        """
        merged = dict(self.learned_preferences)
        # Explicit preferences override learned
        merged.update(self.preferences)
        return merged


@dataclass
class InteractionRecord:
    """A single user interaction record for preference learning.

    Attributes:
        id: Unique record identifier.
        user_id: User who performed the interaction.
        timestamp: When the interaction occurred.
        query: User's query text.
        response: Assistant's response text (truncated).
        feedback: User feedback type.
        model_used: Model ID that handled the request.
        session_id: Session identifier.
        domain: Detected domain (if any).
        response_time_sec: Response latency in seconds.
        tokens_used: Token count dict.
        metadata: Free-form metadata.
    """

    id: str = field(
        default_factory=lambda: f"int_{uuid.uuid4().hex[:12]}"
    )
    user_id: str = ""
    timestamp: datetime = field(default_factory=datetime.now)
    query: str = ""
    response: str = ""
    feedback: FeedbackType = FeedbackType.NONE
    model_used: str = ""
    session_id: str = ""
    domain: str = ""
    response_time_sec: float = 0.0
    tokens_used: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "timestamp": self.timestamp.isoformat(),
            "query": self.query,
            "response": self.response,
            "feedback": self.feedback.value
            if isinstance(self.feedback, FeedbackType)
            else str(self.feedback),
            "model_used": self.model_used,
            "session_id": self.session_id,
            "domain": self.domain,
            "response_time_sec": self.response_time_sec,
            "tokens_used": dict(self.tokens_used),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, d: dict) -> InteractionRecord:
        """Deserialize from dict."""
        ts = d.get("timestamp")
        if isinstance(ts, str):
            try:
                ts = datetime.fromisoformat(ts)
            except (ValueError, TypeError):
                ts = datetime.now()
        elif not isinstance(ts, datetime):
            ts = datetime.now()

        fb = d.get("feedback", "none")
        if isinstance(fb, str):
            try:
                fb = FeedbackType(fb)
            except ValueError:
                fb = FeedbackType.NONE

        return cls(
            id=d.get("id", f"int_{uuid.uuid4().hex[:12]}"),
            user_id=d.get("user_id", ""),
            timestamp=ts,
            query=d.get("query", ""),
            response=d.get("response", ""),
            feedback=fb,
            model_used=d.get("model_used", ""),
            session_id=d.get("session_id", ""),
            domain=d.get("domain", ""),
            response_time_sec=d.get("response_time_sec", 0.0),
            tokens_used=d.get("tokens_used", {}),
            metadata=d.get("metadata", {}),
        )


@dataclass
class PreferenceUpdate:
    """A proposed preference update from the learner.

    Attributes:
        key: Preference key (e.g., "model_preference").
        value: Proposed value.
        confidence: Confidence score in [0, 1].
        source: Source of the update ("learned" or "explicit").
        evidence_count: Number of data points supporting this update.
    """

    key: str = ""
    value: Any = None
    confidence: float = 0.0
    source: str = "learned"
    evidence_count: int = 0

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "confidence": self.confidence,
            "source": self.source,
            "evidence_count": self.evidence_count,
        }


@dataclass
class ModelUsageStats:
    """Aggregated model usage statistics for a user.

    Attributes:
        model_counts: model_id -> usage count.
        total_requests: Total number of requests.
        avg_response_time_sec: Average response time.
        avg_tokens_per_request: Average tokens consumed.
        favorite_model: Most frequently used model.
    """

    model_counts: dict = field(default_factory=dict)
    total_requests: int = 0
    avg_response_time_sec: float = 0.0
    avg_tokens_per_request: float = 0.0
    favorite_model: str = ""

    def to_dict(self) -> dict:
        return {
            "model_counts": dict(self.model_counts),
            "total_requests": self.total_requests,
            "avg_response_time_sec": self.avg_response_time_sec,
            "avg_tokens_per_request": self.avg_tokens_per_request,
            "favorite_model": self.favorite_model,
        }


@dataclass
class PreferenceSnapshot:
    """A point-in-time snapshot of user preferences.

    Used for auditing preference changes over time.

    Attributes:
        user_id: User identifier.
        timestamp: When the snapshot was taken.
        preferences: Merged preferences at this point.
        interaction_count: Total interactions at this point.
        confidence_scores: Confidence per preference.
    """

    user_id: str = ""
    timestamp: datetime = field(default_factory=datetime.now)
    preferences: dict = field(default_factory=dict)
    interaction_count: int = 0
    confidence_scores: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "timestamp": self.timestamp.isoformat(),
            "preferences": dict(self.preferences),
            "interaction_count": self.interaction_count,
            "confidence_scores": dict(self.confidence_scores),
        }
