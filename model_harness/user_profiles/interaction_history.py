"""
Interaction History (Phase 8) — Tracks user interactions for preference learning.

Stores InteractionRecords with:
  - Per-user history (ring buffer with configurable max size)
  - In-memory storage with optional JSON persistence
  - Feedback aggregation (positive/negative counts)
  - Model usage statistics extraction
  - Search by time range, session, model, feedback type
  - Pagination support

Design:
  - Ring buffer per user to bound memory (oldest entries evicted)
  - All operations are synchronous (called from async context)
  - Statistics computed on-demand from stored records
"""

from __future__ import annotations

import json
import logging
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.user_profiles.dtos import (
    FeedbackType,
    InteractionRecord,
    ModelUsageStats,
)

logger = logging.getLogger(__name__)


class InteractionHistory:
    """Per-user interaction history with ring-buffer storage.

    Args:
        max_per_user: Maximum interactions kept per user (ring buffer).
        storage_path: Optional directory for JSON persistence.
    """

    def __init__(
        self,
        max_per_user: int = 500,
        storage_path: Optional[str] = None,
    ) -> None:
        self.max_per_user = max_per_user
        self.storage_path = Path(storage_path) if storage_path else None
        if self.storage_path:
            self.storage_path.mkdir(parents=True, exist_ok=True)

        # user_id -> deque[InteractionRecord]
        self._history: dict[str, deque[InteractionRecord]] = {}

    # ------------------------------------------------------------------ #
    # Record Operations
    # ------------------------------------------------------------------ #

    def record(self, interaction: InteractionRecord) -> str:
        """Add an interaction record.

        Args:
            interaction: The InteractionRecord to add.

        Returns:
            The interaction ID.
        """
        if interaction.user_id not in self._history:
            self._history[interaction.user_id] = deque(
                maxlen=self.max_per_user,
            )
        self._history[interaction.user_id].append(interaction)
        return interaction.id

    def get_record(self, interaction_id: str) -> Optional[InteractionRecord]:
        """Get a specific interaction by ID.

        Searches across all users.
        """
        for records in self._history.values():
            for rec in records:
                if rec.id == interaction_id:
                    return rec
        return None

    def get_user_history(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[InteractionRecord]:
        """Get interaction history for a user.

        Args:
            user_id: User identifier.
            limit: Maximum records to return.
            offset: Number of records to skip (for pagination).

        Returns:
            List of InteractionRecords, newest first.
        """
        records = list(self._history.get(user_id, []))
        # Reverse for newest-first
        records.reverse()
        # Apply offset + limit
        return records[offset:offset + limit]

    def clear(self, user_id: str) -> int:
        """Clear all interaction history for a user.

        Args:
            user_id: User to clear.

        Returns:
            Number of records removed.
        """
        records = self._history.pop(user_id, None)
        return len(records) if records else 0

    def count(self, user_id: str) -> int:
        """Return the number of interactions for a user."""
        return len(self._history.get(user_id, []))

    def count_all(self) -> int:
        """Return total interaction count across all users."""
        return sum(len(records) for records in self._history.values())

    # ------------------------------------------------------------------ #
    # Search
    # ------------------------------------------------------------------ #

    def search(
        self,
        user_id: str,
        *,
        session_id: Optional[str] = None,
        model_used: Optional[str] = None,
        feedback: Optional[FeedbackType] = None,
        domain: Optional[str] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: int = 50,
    ) -> list[InteractionRecord]:
        """Search interactions with filters.

        Args:
            user_id: User to search.
            session_id: Filter by session.
            model_used: Filter by model.
            feedback: Filter by feedback type.
            domain: Filter by domain.
            start_time: Filter after this time.
            end_time: Filter before this time.
            limit: Max results.

        Returns:
            List of matching records, newest first.
        """
        records = self.get_user_history(user_id, limit=self.max_per_user)
        results = []

        for rec in records:
            if session_id is not None and rec.session_id != session_id:
                continue
            if model_used is not None and rec.model_used != model_used:
                continue
            if feedback is not None and rec.feedback != feedback:
                continue
            if domain is not None and rec.domain != domain:
                continue
            if start_time is not None and rec.timestamp < start_time:
                continue
            if end_time is not None and rec.timestamp > end_time:
                continue
            results.append(rec)

        return results[:limit]

    # ------------------------------------------------------------------ #
    # Feedback Aggregation
    # ------------------------------------------------------------------ #

    def feedback_summary(self, user_id: str) -> dict[str, int]:
        """Aggregate feedback counts for a user.

        Returns:
            Dict mapping FeedbackType values to counts.
        """
        records = self._history.get(user_id, deque())
        summary: dict[str, int] = {}

        for rec in records:
            key = rec.feedback.value if isinstance(
                rec.feedback, FeedbackType
            ) else str(rec.feedback)
            summary[key] = summary.get(key, 0) + 1

        return summary

    def positive_count(self, user_id: str) -> int:
        """Count positive feedback signals."""
        positive_types = {
            FeedbackType.THUMBS_UP,
            FeedbackType.EXPLICIT_POSITIVE,
            FeedbackType.IMPLICIT_POSITIVE,
        }
        records = self._history.get(user_id, deque())
        return sum(1 for r in records if r.feedback in positive_types)

    def negative_count(self, user_id: str) -> int:
        """Count negative feedback signals."""
        negative_types = {
            FeedbackType.THUMBS_DOWN,
            FeedbackType.EXPLICIT_NEGATIVE,
            FeedbackType.IMPLICIT_NEGATIVE,
        }
        records = self._history.get(user_id, deque())
        return sum(1 for r in records if r.feedback in negative_types)

    # ------------------------------------------------------------------ #
    # Statistics
    # ------------------------------------------------------------------ #

    def model_usage_stats(self, user_id: str) -> ModelUsageStats:
        """Compute model usage statistics for a user.

        Returns:
            ModelUsageStats with per-model counts and averages.
        """
        records = list(self._history.get(user_id, deque()))
        if not records:
            return ModelUsageStats()

        model_counts: dict[str, int] = {}
        total_time = 0.0
        total_tokens = 0

        for rec in records:
            if rec.model_used:
                model_counts[rec.model_used] = (
                    model_counts.get(rec.model_used, 0) + 1
                )
            total_time += rec.response_time_sec
            total_tokens += rec.tokens_used.get("total", 0)

        # Determine favorite model (most used)
        favorite = ""
        if model_counts:
            favorite = max(
                model_counts, key=lambda k: model_counts[k],
            )

        return ModelUsageStats(
            model_counts=model_counts,
            total_requests=len(records),
            avg_response_time_sec=(
                total_time / len(records) if records else 0.0
            ),
            avg_tokens_per_request=(
                total_tokens / len(records) if records else 0.0
            ),
            favorite_model=favorite,
        )

    def domain_distribution(self, user_id: str) -> dict[str, int]:
        """Count interactions per domain for a user.

        Returns:
            Dict mapping domain_id -> interaction count.
        """
        records = self._history.get(user_id, deque())
        dist: dict[str, int] = {}
        for rec in records:
            if rec.domain:
                dist[rec.domain] = dist.get(rec.domain, 0) + 1
        return dist

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def persist_user(self, user_id: str) -> bool:
        """Persist a user's interaction history to disk.

        Args:
            user_id: User to persist.

        Returns:
            True if persisted.
        """
        if not self.storage_path:
            return False

        records = list(self._history.get(user_id, []))
        data = [r.to_dict() for r in records]
        filepath = self._user_filepath(user_id)
        filepath.write_text(
            json.dumps(data, indent=2, default=str),
            encoding="utf-8",
        )
        return True

    def load_user(self, user_id: str) -> int:
        """Load a user's history from disk.

        Returns:
            Number of records loaded.
        """
        if not self.storage_path:
            return 0

        filepath = self._user_filepath(user_id)
        if not filepath.exists():
            return 0

        try:
            data = json.loads(filepath.read_text(encoding="utf-8"))
            records = [InteractionRecord.from_dict(d) for d in data]
            self._history[user_id] = deque(records, maxlen=self.max_per_user)
            return len(records)
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning("Failed to load history for %s: %s", user_id, e)
            return 0

    def _user_filepath(self, user_id: str) -> Path:
        """Return the file path for a user's history."""
        safe_id = user_id.replace("/", "_").replace("\\", "_").replace(":", "_")
        return self.storage_path / f"{safe_id}_history.json"
