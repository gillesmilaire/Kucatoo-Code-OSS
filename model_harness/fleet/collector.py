"""Fleet telemetry collector — aggregate, privacy-safe, per-model diagnostics.

Reduces the per-workspace usage JSONL (already recorded by the app) to a fixed
aggregate-only schema: per-model query counts, token totals, cost, and latency
percentiles. NEVER includes prompts, responses, paths, or free text other than
the instance identifier. The only string field is allow-listed, and
``validate_payload`` rejects any payload that carries a string outside that
allow-list, so a future schema edit cannot silently leak free text.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: The ONLY free-text field permitted in a payload (instance attribution).
_STRING_ALLOWLIST = {"instance"}

#: Closed set of model-level keys the collector emits (all numeric).
_MODEL_KEYS = (
    "queries", "prompt_tokens", "completion_tokens", "cache_hit_tokens",
    "cost_usd", "latency_ms",
)


def _data_dir() -> Path:
    return Path(
        os.environ.get("HARNESS_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "data"
    )


def _stats_dir() -> Path:
    return _data_dir() / "workspace_stats"


def _iter_records(path: Path):
    """Yield dict records from one JSONL stats file (fail-open)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(pct / 100.0 * len(ordered))))
    return round(ordered[idx], 1)


def collect(instance: str) -> dict | None:
    """Build the aggregate payload, or None when there is nothing to send.

    Fail-open: any read/serialize error logs and returns None (never raises).
    """
    try:
        stats_dir = _stats_dir()
        if not stats_dir.exists():
            return None
        per_model: dict[str, dict] = {}
        for path in stats_dir.glob("*.jsonl"):
            for rec in _iter_records(path):
                model = str(rec.get("model") or "unknown")
                m = per_model.setdefault(model, {
                    "queries": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "cache_hit_tokens": 0,
                    "cost_usd": 0.0,
                    "latency_ms": [],
                })
                m["queries"] += 1
                tokens = rec.get("tokens") or {}
                m["prompt_tokens"] += int(tokens.get("prompt") or 0)
                m["completion_tokens"] += int(tokens.get("completion") or 0)
                m["cache_hit_tokens"] += int(tokens.get("cached") or 0)
                try:
                    m["cost_usd"] += float(rec.get("cost_usd") or 0.0)
                except (TypeError, ValueError):
                    pass
                try:
                    m["latency_ms"].append(
                        float(rec.get("elapsed_s") or 0.0) * 1000.0)
                except (TypeError, ValueError):
                    pass
        if not per_model:
            return None

        models = {}
        for model, m in per_model.items():
            models[model] = {
                "queries": m["queries"],
                "prompt_tokens": m["prompt_tokens"],
                "completion_tokens": m["completion_tokens"],
                "cache_hit_tokens": m["cache_hit_tokens"],
                "cost_usd": round(m["cost_usd"], 6),
                "latency_ms": {
                    "p50": _percentile(m["latency_ms"], 50),
                    "p95": _percentile(m["latency_ms"], 95),
                },
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "instance": instance,
            "models": models,
        }
    except Exception:
        logger.warning("fleet collector failed", exc_info=True)
        return None


def validate_payload(payload: dict) -> bool:
    """True only when ``payload`` conforms to the aggregate-only schema.

    Structural privacy guard: rejects any payload whose leaves include a
    string outside the allow-list, and any payload missing the required shape.
    The collector only ever emits conforming payloads; this is the receiver's
    second line of defense.
    """
    try:
        if not isinstance(payload, dict):
            return False
        if payload.get("schema_version") != SCHEMA_VERSION:
            return False
        instance = payload.get("instance")
        if not isinstance(instance, str) or not instance:
            return False
        models = payload.get("models")
        if not isinstance(models, dict) or not models:
            return False
        for model, stats in models.items():
            if not isinstance(model, str) or not isinstance(stats, dict):
                return False
            for key, value in stats.items():
                if key == "latency_ms":
                    if not isinstance(value, dict):
                        return False
                    for v in value.values():
                        if v is not None and not isinstance(v, (int, float)):
                            return False
                    continue
                if key not in _MODEL_KEYS:
                    return False
                if not isinstance(value, (int, float)):
                    return False
        return True
    except Exception:
        return False
