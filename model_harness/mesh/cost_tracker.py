"""
Cost Tracker & Budget Management for Provider Mesh (Phase 1).

Tracks per-model, per-user, and aggregate costs.
Supports daily budgets and monthly hard caps.

AC coverage:
  AC-1.12: token recording with cost calculation
  AC-1.13: cost per query logged at DEBUG level
  AC-1.14: cumulative session cost queryable
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from typing import Optional

from model_harness.mesh.dtos import UsageRecord

logger = logging.getLogger(__name__)


class CostTracker:
    """Track per-model, per-user, and aggregate costs."""

    def __init__(self):
        self._records: list[UsageRecord] = []
        self._budgets: dict[str, float] = {}  # model_id → daily budget
        self._monthly_hard_cap: float = float("inf")
        self._session_costs: dict[str, float] = defaultdict(float)

    def set_budget(self, model_id: str, daily_limit: float) -> None:
        """Set a daily budget for a model."""
        self._budgets[model_id] = daily_limit

    def set_monthly_hard_cap(self, cap: float) -> None:
        """Set an aggregate monthly hard cap."""
        self._monthly_hard_cap = cap

    def record_usage(
        self,
        model_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_per_1k_input: float = 0.0,
        cost_per_1k_output: float = 0.0,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        cached_tokens: int = 0,
        prompt_cache_hit_tokens: int = 0,
        prompt_cache_miss_tokens: int = 0,
        cache_price_ratio: float = 1.0,
    ) -> float:
        """Record a usage event and return the calculated cost.

        Args:
            model_id: The model that was used.
            prompt_tokens: Number of input tokens consumed.
            completion_tokens: Number of output tokens consumed.
            cost_per_1k_input: Cost per 1K input tokens (USD).
            cost_per_1k_output: Cost per 1K output tokens (USD).
            user_id: Optional user identifier.
            session_id: Optional session identifier.
            cached_tokens: Prompt tokens served from cache (OpenAI/Moonshot
                ``prompt_tokens_details.cached_tokens`` shape).
            prompt_cache_hit_tokens: Cache-hit prompt tokens (DeepSeek shape).
            prompt_cache_miss_tokens: Cache-miss prompt tokens (DeepSeek shape).

        Returns:
            The calculated cost in USD.
        """
        # Cache-aware input cost (2026-08-15 calibration work): cached
        # prompt tokens bill at cache_price_ratio x the input price
        # (DeepSeek documents 0.1; default 1.0 = legacy behavior for
        # providers without a documented cache price).
        cached = max(0, min(cached_tokens or prompt_cache_hit_tokens or 0,
                            prompt_tokens))
        uncached = max(0, prompt_tokens - cached)
        input_cost = (
            (uncached + cached * cache_price_ratio) / 1000
        ) * cost_per_1k_input
        output_cost = (completion_tokens / 1000) * cost_per_1k_output
        total_cost = round(input_cost + output_cost, 6)

        record = UsageRecord(
            model_id=model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=total_cost,
            user_id=user_id,
            session_id=session_id,
            cached_tokens=cached_tokens,
            prompt_cache_hit_tokens=prompt_cache_hit_tokens,
            prompt_cache_miss_tokens=prompt_cache_miss_tokens,
        )
        self._records.append(record)

        if session_id:
            self._session_costs[session_id] += total_cost

        logger.debug(
            "Cost record: model=%s, prompt_tokens=%d, completion_tokens=%d, "
            "cost=$%.6f, session=%s",
            model_id, prompt_tokens, completion_tokens, total_cost,
            session_id or "N/A",
        )

        return total_cost

    def daily_cost(self, model_id: Optional[str] = None) -> float:
        """Return total cost for today, optionally filtered by model.

        Args:
            model_id: If provided, filter to this model only.

        Returns:
            Total cost in USD for today.
        """
        today = datetime.now().date()
        total = 0.0
        for r in self._records:
            if r.timestamp.date() == today:
                if model_id is None or r.model_id == model_id:
                    total += r.cost
        return round(total, 6)

    def monthly_cost(self, model_id: Optional[str] = None) -> float:
        """Return total cost for current month.

        Args:
            model_id: If provided, filter to this model only.

        Returns:
            Total cost in USD for the current month.
        """
        now = datetime.now()
        total = 0.0
        for r in self._records:
            if r.timestamp.year == now.year and r.timestamp.month == now.month:
                if model_id is None or r.model_id == model_id:
                    total += r.cost
        return round(total, 6)

    def within_budget(self, model_id: str) -> bool:
        """Check if a model is within its daily budget.

        Args:
            model_id: The model to check.

        Returns:
            True if within budget (or no budget set).
        """
        budget = self._budgets.get(model_id, float("inf"))
        return self.daily_cost(model_id) < budget

    def within_monthly_cap(self) -> bool:
        """Check if total monthly spend is within the hard cap.

        Returns:
            True if total monthly cost < monthly hard cap.
        """
        return self.monthly_cost() < self._monthly_hard_cap

    def get_session_cost(self, session_id: str) -> float:
        """Get cumulative cost for a session.

        AC-1.14: returns total within 10ms (in-memory lookup).
        """
        return round(self._session_costs.get(session_id, 0.0), 6)

    def get_all_records(self) -> list[UsageRecord]:
        """Return all usage records (for reporting/export)."""
        return list(self._records)

    def reset(self) -> None:
        """Clear all records and session costs."""
        self._records.clear()
        self._session_costs.clear()

    def get_cache_summary(self) -> dict:
        """Aggregate prompt-cache stats across all records.

        ``cached_tokens`` (OpenAI/Moonshot) and ``prompt_cache_hit_tokens``
        (DeepSeek) are alternative spellings of the same counter, so per
        record the hit total takes whichever is set. The hit rate is
        cache-hit tokens over all prompt tokens — cache hits are usually
        billed lower, so this approximates the realized discount.
        """
        prompt_total = 0
        hit_total = 0
        miss_total = 0
        for r in self._records:
            prompt_total += r.prompt_tokens
            hit_total += max(r.cached_tokens, r.prompt_cache_hit_tokens)
            miss_total += r.prompt_cache_miss_tokens
        rate = (hit_total / prompt_total) if prompt_total else 0.0
        return {
            "prompt_tokens": prompt_total,
            "cache_hit_tokens": hit_total,
            "cache_miss_tokens": miss_total,
            "cache_hit_rate": round(rate, 4),
        }

    def get_cost_summary(self) -> dict:
        """Return a summary of costs by model."""
        by_model: dict[str, float] = defaultdict(float)
        for r in self._records:
            by_model[r.model_id] += r.cost
        return {
            "daily_total": self.daily_cost(),
            "monthly_total": self.monthly_cost(),
            "by_model": dict(by_model),
            "session_count": len(self._session_costs),
            "total_records": len(self._records),
            "cache": self.get_cache_summary(),
        }
