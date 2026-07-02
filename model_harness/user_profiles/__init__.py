"""
H8: User Personalization — User profiles, preference learning, personal memory.

Stores user preferences, interaction history, and learned patterns
to personalize model interactions over time.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any, Optional

from model_harness.core.interfaces import IUserProfiles

logger = logging.getLogger(__name__)


class UserProfileStore(IUserProfiles):
    """
    User profile management with preference learning (H8).

    Features:
    - Persistent user profiles (SQLite)
    - Preference inference from interaction history
    - Personalization context for system prompts
    - Model preference tracking
    - Usage statistics per user
    """

    def __init__(self, db_path: str = "data/users.db"):
        self._db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

        # In-memory cache for active users
        self._cache: dict[str, dict] = {}

    def _init_db(self) -> None:
        """Initialize the database schema."""
        with sqlite3.connect(self._db_path) as conn:
            # User profiles
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT,
                    preferences TEXT DEFAULT '{}',
                    metadata TEXT DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)

            # Interaction history
            conn.execute("""
                CREATE TABLE IF NOT EXISTS interactions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    query TEXT NOT NULL,
                    response TEXT,
                    model_used TEXT,
                    feedback TEXT,
                    tokens_used INTEGER DEFAULT 0,
                    cost_usd REAL DEFAULT 0.0,
                    latency_ms REAL DEFAULT 0.0,
                    timestamp REAL NOT NULL,
                    metadata TEXT DEFAULT '{}'
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_interactions_user
                ON interactions(user_id, timestamp DESC)
            """)

            # User preferences (learned)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS learned_preferences (
                    user_id TEXT NOT NULL,
                    preference_key TEXT NOT NULL,
                    preference_value TEXT NOT NULL,
                    confidence REAL DEFAULT 0.5,
                    sample_count INTEGER DEFAULT 1,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (user_id, preference_key)
                )
            """)

            # Model preferences per user
            conn.execute("""
                CREATE TABLE IF NOT EXISTS model_preferences (
                    user_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    usage_count INTEGER DEFAULT 0,
                    avg_satisfaction REAL DEFAULT 0.0,
                    PRIMARY KEY (user_id, model_id)
                )
            """)

            conn.commit()

    # ─── Profile Management ────────────────────────────────────

    async def get_profile(self, user_id: str) -> Optional[dict]:
        """Get a user's profile."""
        # Check cache first
        if user_id in self._cache:
            return self._cache[user_id]

        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM user_profiles WHERE user_id = ?",
                (user_id,),
            ).fetchone()

        if not row:
            return None

        profile = {
            "user_id": row["user_id"],
            "display_name": row["display_name"],
            "preferences": json.loads(row["preferences"]),
            "metadata": json.loads(row["metadata"]),
            "created_at": datetime.fromtimestamp(row["created_at"]),
            "updated_at": datetime.fromtimestamp(row["updated_at"]),
        }
        self._cache[user_id] = profile
        return profile

    async def create_profile(
        self,
        user_id: str,
        display_name: str | None = None,
        preferences: dict | None = None,
    ) -> dict:
        """Create a new user profile."""
        now = time.time()
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO user_profiles
                (user_id, display_name, preferences, metadata, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    display_name or user_id,
                    json.dumps(preferences or {}),
                    "{}",
                    now,
                    now,
                ),
            )
            conn.commit()

        profile = {
            "user_id": user_id,
            "display_name": display_name or user_id,
            "preferences": preferences or {},
            "metadata": {},
            "created_at": datetime.fromtimestamp(now),
            "updated_at": datetime.fromtimestamp(now),
        }
        self._cache[user_id] = profile
        return profile

    async def update_profile(self, user_id: str, updates: dict) -> None:
        """Update user profile fields."""
        profile = await self.get_profile(user_id)
        if not profile:
            profile = await self.create_profile(user_id)

        # Merge updates
        for key, value in updates.items():
            if key == "preferences":
                profile["preferences"].update(value)
            elif key == "metadata":
                profile["metadata"].update(value)
            elif key == "display_name":
                profile["display_name"] = value

        now = time.time()
        profile["updated_at"] = datetime.fromtimestamp(now)

        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE user_profiles
                SET display_name = ?, preferences = ?, metadata = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    profile["display_name"],
                    json.dumps(profile["preferences"]),
                    json.dumps(profile["metadata"]),
                    now,
                    user_id,
                ),
            )
            conn.commit()

        self._cache[user_id] = profile

    # ─── Preference Learning ───────────────────────────────────

    async def get_preferences(self, user_id: str) -> dict:
        """Get learned user preferences."""
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM learned_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchall()

        return {
            row["preference_key"]: {
                "value": json.loads(row["preference_value"]),
                "confidence": row["confidence"],
                "sample_count": row["sample_count"],
            }
            for row in rows
        }

    async def set_preference(
        self,
        user_id: str,
        key: str,
        value: Any,
        confidence: float = 0.5,
    ) -> None:
        """Set a learned preference for a user."""
        now = time.time()
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO learned_preferences
                (user_id, preference_key, preference_value, confidence, sample_count, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (user_id, key, json.dumps(value), confidence, now),
            )
            conn.commit()

    async def record_interaction(
        self,
        user_id: str,
        query: str,
        response: str,
        feedback: str | None = None,
        model_used: str = "",
        tokens_used: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
    ) -> None:
        """
        Record a user interaction for preference learning.

        This data is used to infer preferences over time:
        - Preferred models
        - Preferred response styles (concise vs. detailed)
        - Common query domains
        - Optimal temperature/token settings
        """
        interaction_id = f"int_{uuid.uuid4().hex[:12]}"
        now = time.time()

        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO interactions
                (id, user_id, query, response, model_used, feedback,
                 tokens_used, cost_usd, latency_ms, timestamp, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    interaction_id, user_id, query, response,
                    model_used, feedback, tokens_used, cost_usd,
                    latency_ms, now, "{}",
                ),
            )
            conn.commit()

        # Ensure profile exists
        await self.get_profile(user_id) or await self.create_profile(user_id)

        # Update model preference if model was used
        if model_used:
            with sqlite3.connect(self._db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO model_preferences (user_id, model_id, usage_count, avg_satisfaction)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(user_id, model_id) DO UPDATE SET
                        usage_count = usage_count + 1,
                        avg_satisfaction = (avg_satisfaction * usage_count + ?) / (usage_count + 1)
                    """,
                    (
                        user_id, model_used,
                        1.0 if feedback == "positive" else 0.0,
                        1.0 if feedback == "positive" else 0.0,
                    ),
                )
                conn.commit()

        # Infer preferences from this interaction
        await self._infer_preferences(user_id, query, response, feedback)

    async def _infer_preferences(
        self,
        user_id: str,
        query: str,
        response: str,
        feedback: str | None,
    ) -> None:
        """
        Infer user preferences from an interaction.

        Simple heuristics:
        - Query length → preference for detail level
        - Response length → whether user likes detailed answers
        - Query domain keywords → domain interests
        """
        # Response length preference
        if len(response) > 1000:
            await self.set_preference(
                user_id, "preferred_detail_level", "detailed",
                confidence=0.6,
            )
        elif len(response) < 200:
            await self.set_preference(
                user_id, "preferred_detail_level", "concise",
                confidence=0.6,
            )

        # Query length preference
        if len(query) > 500:
            await self.set_preference(
                user_id, "user_is_detailed_writer", True,
                confidence=0.7,
            )

        # Domain detection (simple keyword matching)
        domain_keywords = {
            "coding": ["code", "function", "bug", "error", "python", "javascript", "api"],
            "writing": ["write", "draft", "edit", "article", "blog", "essay"],
            "analysis": ["analyze", "data", "metrics", "report", "trend"],
            "planning": ["plan", "schedule", "organize", "timeline", "project"],
        }

        for domain, keywords in domain_keywords.items():
            if any(kw in query.lower() for kw in keywords):
                existing = await self.get_preferences(user_id)
                domain_key = f"interest_{domain}"
                count = existing.get(domain_key, {}).get("value", 0) + 1
                await self.set_preference(
                    user_id, domain_key, count,
                    confidence=min(0.9, 0.5 + count * 0.1),
                )

    # ─── Personalization Context ───────────────────────────────

    async def get_system_prompt_context(self, user_id: str) -> str:
        """
        Generate personalization context for system prompts.

        Returns a string that can be injected into the system prompt
        to personalize the model's behavior for this user.
        """
        profile = await self.get_profile(user_id)
        if not profile:
            return ""

        preferences = await self.get_preferences(user_id)
        lines = ["## User Personalization\n"]

        # Display name
        if profile["display_name"]:
            lines.append(f"- User: {profile['display_name']}")

        # Preferred detail level
        detail = preferences.get("preferred_detail_level", {})
        if detail.get("value"):
            lines.append(f"- Preferred detail level: {detail['value']}")

        # Domain interests
        interests = []
        for key, val in preferences.items():
            if key.startswith("interest_") and val.get("confidence", 0) > 0.5:
                interests.append(key.replace("interest_", ""))
        if interests:
            lines.append(f"- Domains of interest: {', '.join(interests)}")

        # Preferred models
        preferred_models = await self._get_preferred_models(user_id)
        if preferred_models:
            lines.append(f"- Previously used models: {', '.join(preferred_models[:3])}")

        # Interaction stats
        interaction_count = await self._get_interaction_count(user_id)
        if interaction_count > 0:
            lines.append(f"- Previous interactions: {interaction_count}")

        return "\n".join(lines) if len(lines) > 1 else ""

    async def _get_preferred_models(self, user_id: str) -> list[str]:
        """Get the user's most-used models."""
        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT model_id, usage_count
                FROM model_preferences
                WHERE user_id = ?
                ORDER BY usage_count DESC
                LIMIT 5
                """,
                (user_id,),
            ).fetchall()
        return [r[0] for r in rows]

    async def _get_interaction_count(self, user_id: str) -> int:
        """Get the total number of interactions for a user."""
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM interactions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return row[0] if row else 0

    # ─── Interaction History ───────────────────────────────────

    async def get_history(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]:
        """Get a user's interaction history."""
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM interactions
                WHERE user_id = ?
                ORDER BY timestamp DESC
                LIMIT ? OFFSET ?
                """,
                (user_id, limit, offset),
            ).fetchall()

        return [
            {
                "id": r["id"],
                "query": r["query"][:200],
                "response": r["response"][:200] if r["response"] else None,
                "model_used": r["model_used"],
                "feedback": r["feedback"],
                "tokens_used": r["tokens_used"],
                "cost_usd": r["cost_usd"],
                "timestamp": datetime.fromtimestamp(r["timestamp"]),
            }
            for r in rows
        ]

    # ─── Statistics ────────────────────────────────────────────

    @property
    def stats(self) -> dict:
        """Get user profile store statistics."""
        with sqlite3.connect(self._db_path) as conn:
            user_count = conn.execute(
                "SELECT COUNT(*) FROM user_profiles"
            ).fetchone()[0]
            interaction_count = conn.execute(
                "SELECT COUNT(*) FROM interactions"
            ).fetchone()[0]

        return {
            "total_users": user_count,
            "total_interactions": interaction_count,
            "cached_users": len(self._cache),
            "db_path": self._db_path,
        }
