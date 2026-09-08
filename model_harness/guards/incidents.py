"""
Guard incident log + aggregation helpers.

Ported from the source app's ``app/guards/incident.py``, adapted to
dict-based entries instead of GuardEvent DB rows, and following the same
JSONL discipline as ``model_harness/validation/incidents.py`` (ts field,
kind field, json.dumps ensure_ascii=False default=str, mkdir parents,
never raise, in-memory .entries).

``GuardIncidentLog`` is the append-only sink the pipeline writes to;
``build_summary`` aggregates a list of entries into a JSON-ready report;
``resolve_window`` turns user-facing window args into a UTC datetime pair.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
from collections import Counter
from typing import Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)


class GuardIncidentLog:
    """Append-only guard incident log (JSONL file + in-memory entries).

    NEVER raises — a logging failure must not crash the guard pipeline.
    """

    def __init__(self, log_path: str):
        self.log_path = str(log_path)
        try:
            os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
        except OSError as exc:
            logger.warning("GuardIncidentLog: cannot create log dir: %s", exc)
        self._entries: list[dict] = []

    # ── writing ──────────────────────────────────────────────────

    def log_event(self, **fields) -> dict:
        """Append one entry (ts is stamped automatically)."""
        entry = {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        entry.update(fields)
        self._entries.append(entry)
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:
            logger.warning("GuardIncidentLog: write failed: %s", exc)
        return entry

    # ── reading ──────────────────────────────────────────────────

    @property
    def entries(self) -> list[dict]:
        return list(self._entries)


def resolve_window(
    hours: Optional[float] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    yesterday: bool = False,
) -> Tuple[datetime.datetime, datetime.datetime]:
    """Turn user args into a (start, end) timezone-aware UTC datetime pair.

    Ported from the source's ``resolve_window``; ``datetime.utcnow()``
    replaced with timezone-aware UTC datetimes.
    """
    utc = datetime.timezone.utc
    now = datetime.datetime.now(utc)
    if yesterday:
        today = datetime.datetime(now.year, now.month, now.day, tzinfo=utc)
        start_dt = today - datetime.timedelta(days=1)
        end_dt = today - datetime.timedelta(microseconds=1)
        return start_dt, end_dt
    if start:
        start_dt = datetime.datetime.fromisoformat(start)
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=utc)
        if end:
            end_dt = datetime.datetime.fromisoformat(end)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=utc)
        else:
            end_dt = now
        return start_dt, end_dt
    h = hours if hours is not None else 24.0
    return now - datetime.timedelta(hours=h), now


def build_summary(entries: Iterable[dict]) -> Dict:
    """Aggregate a list of guard-event dict entries into a JSON-ready summary.

    Ported from the source's ``build_summary`` with field access adapted
    from ORM rows to dicts. ``fail_open_applied`` is derived: an entry
    with ``had_error`` whose decision is ``log_only`` means the fail-open
    policy path was applied for that event.
    """
    entries = list(entries)
    stages: Counter = Counter()
    decisions: Counter = Counter()
    triggering_categories: Counter = Counter()
    triggering_providers: Counter = Counter()
    reason_samples: Counter = Counter()
    had_error = 0
    fail_open_applied = 0
    csam_flag = 0
    total_latency = 0.0
    latency_samples = []
    earliest = None
    latest = None

    for ev in entries:
        stage = ev.get("stage")
        if stage:
            stages[stage] += 1
        decision = ev.get("decision")
        if decision:
            decisions[decision] += 1
        cat = ev.get("triggering_category")
        if cat:
            triggering_categories[cat] += 1
        for pid in ev.get("triggering_providers") or []:
            triggering_providers[str(pid).strip()] += 1
        reason = ev.get("reason")
        if reason:
            reason_samples[str(reason)[:120]] += 1
        ev_had_error = bool(ev.get("had_error"))
        if ev_had_error:
            had_error += 1
            if decision == "log_only":
                fail_open_applied += 1
        if ev.get("csam_flag"):
            csam_flag += 1
        latency = ev.get("latency_ms")
        if latency is not None:
            total_latency += latency
            latency_samples.append(latency)
        ts = ev.get("ts")
        if ts:
            if earliest is None or ts < earliest:
                earliest = ts
            if latest is None or ts > latest:
                latest = ts

    latency_samples.sort()
    n = len(latency_samples)
    p50 = latency_samples[n // 2] if n else None
    p95 = latency_samples[int(n * 0.95)] if n else None
    p99 = latency_samples[int(n * 0.99)] if n else None

    # Build a short English verdict that matches the source's wording.
    errs = had_error
    fails = fail_open_applied
    if len(entries) == 0:
        verdict = "no-data"
        verdict_text = "No events in window."
    elif errs == 0:
        verdict = "no-errors"
        verdict_text = (
            "No provider errors recorded. If this window covers the "
            "reported incident, the failure did NOT reach the guard "
            "pipeline — look upstream (LLM route, HTTP client, auth)."
        )
    elif fails > 0:
        verdict = "fail-open-ok"
        verdict_text = (
            f"fail_open_applied=true on {fails} of {errs} errored rows. "
            "Fail-open DID trigger; the kill-switch is a correct hedge."
        )
    else:
        verdict = "fail-open-missing"
        verdict_text = (
            f"had_error=true on {errs} rows but fail_open_applied=true "
            "on 0. Fail-open did NOT trigger — the real bug is "
            "elsewhere (exception before PolicyEngine.evaluate, or "
            "bad provider parsing returning non-error decision)."
        )

    return {
        "total_events": len(entries),
        "earliest": earliest,
        "latest": latest,
        "had_error_count": had_error,
        "fail_open_applied_count": fail_open_applied,
        "csam_flag_count": csam_flag,
        "stages": dict(stages),
        "decisions": dict(decisions),
        "triggering_categories": dict(triggering_categories),
        "triggering_providers": dict(triggering_providers),
        "top_reasons": reason_samples.most_common(50),
        "latency_ms": {
            "avg": round(total_latency / n, 1) if n else None,
            "p50": p50,
            "p95": p95,
            "p99": p99,
        },
        "verdict": verdict,
        "verdict_text": verdict_text,
    }
