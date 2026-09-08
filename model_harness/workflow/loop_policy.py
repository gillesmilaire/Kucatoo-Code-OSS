"""
Loop policy for the autopilot engine: ``<DATA_DIR>/loop_policy.json``.

The policy is the single source of truth for *how* the profile-optimization
loop runs itself on the Jobs page ("Autopilot"):

  - ``autonomy``        ``manual`` | ``review_adopt`` — in ``review_adopt``
                        the engine runs baseline/optimize/evaluate on its
                        own; adoption is ALWAYS a human click (the plan's
                        ``full`` auto-adopt level is intentionally not
                        offered).
  - ``daily``/``weekly``/``monthly_budget_usd``   hard spend gates; the
                        tightest one binds (see loop_engine.run_autopilot_once).
  - ``max_runs_per_day``                       daily run-count cap.
  - ``min_new_traces``  Phase 3 evidence gate: the optimizer only runs for
                        a model when at least N new low-scored traces
                        landed since its last proposal (0 = gate off).
  - ``models.<id>``     ``{enabled, priority, run_cap_usd, interval_weeks}``
                        per registered model; ``interval_weeks`` > 1
                        staggers the model across scheduled cycles.
  - ``optimizer_model`` model that writes proposals.
  - ``eval_repetitions`` / ``eval_repetitions_expensive`` /
    ``expensive_over_usd_per_pass``            eval-cost knobs.

Load/save round-trips the file. A missing or corrupt file falls back to
defaults seeded from the model registry. ``load_policy`` NEVER raises.

DATA_DIR resolution mirrors ``workflow/job_runs.py`` (``DATA_DIR`` /
``HARNESS_DATA_DIR`` env vars, default ``data/``); callers that know the
data dir (the scheduler's ``storage_path`` parent) pass it explicitly.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_FILENAME = "loop_policy.json"

# Two live levels only — adoption is always human-gated, so the plan doc's
# "full" auto-adopt mode is not offered.
AUTONOMY_LEVELS = ("manual", "review_adopt")

DEFAULT_DAILY_BUDGET = 20.0
DEFAULT_WEEKLY_BUDGET = 60.0
DEFAULT_MONTHLY_BUDGET = 100.0
DEFAULT_MAX_RUNS_PER_DAY = 6
DEFAULT_OPTIMIZER_MODEL = "glm-5.2"
DEFAULT_EVAL_REPETITIONS = 2
DEFAULT_EVAL_REPETITIONS_EXPENSIVE = 1
DEFAULT_EXPENSIVE_OVER_USD_PER_PASS = 5.0
DEFAULT_RUN_CAP_USD = 5.0
# Phase 3: trace-evidence gate + weekly staggering. A ``min_new_traces``
# of 0 disables the evidence gate; an ``interval_weeks`` of 1 means the
# model is considered on every (weekly) scheduled cycle.
DEFAULT_MIN_NEW_TRACES = 0
DEFAULT_INTERVAL_WEEKS = 1


def policy_path(data_dir=None) -> Path:
    """``<DATA_DIR>/loop_policy.json`` (same resolution as job_runs_path)."""
    if data_dir:
        return Path(data_dir) / _FILENAME
    base = Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or "data"
    )
    return base / _FILENAME


def default_policy(models=None) -> dict:
    """Default policy. Per-model entries are seeded from ``models`` (the
    harness registry keys), priority = declaration order."""
    per_model = {}
    for idx, model in enumerate(list(models or []), start=1):
        per_model[model] = {
            "enabled": True,
            "priority": idx,
            "run_cap_usd": DEFAULT_RUN_CAP_USD,
            "interval_weeks": DEFAULT_INTERVAL_WEEKS,
        }
    return {
        "autonomy": "review_adopt",
        "daily_budget_usd": DEFAULT_DAILY_BUDGET,
        "weekly_budget_usd": DEFAULT_WEEKLY_BUDGET,
        "monthly_budget_usd": DEFAULT_MONTHLY_BUDGET,
        "max_runs_per_day": DEFAULT_MAX_RUNS_PER_DAY,
        "min_new_traces": DEFAULT_MIN_NEW_TRACES,
        "models": per_model,
        "optimizer_model": DEFAULT_OPTIMIZER_MODEL,
        "eval_repetitions": DEFAULT_EVAL_REPETITIONS,
        "eval_repetitions_expensive": DEFAULT_EVAL_REPETITIONS_EXPENSIVE,
        "expensive_over_usd_per_pass": DEFAULT_EXPENSIVE_OVER_USD_PER_PASS,
    }


def _num(value, default) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def normalize(policy, models=None) -> dict:
    """Validate + fill defaults so callers always see a complete policy.

    Unknown keys are dropped; out-of-range values are clamped. Per-model
    entries are kept as-is (validated), and any registered ``models`` not
    already present are seeded with defaults so the UI/engine never sees a
    model the policy is silent on."""
    if not isinstance(policy, dict):
        policy = {}
    out = default_policy(models)

    autonomy = str(policy.get("autonomy") or "").strip()
    out["autonomy"] = autonomy if autonomy in AUTONOMY_LEVELS else "review_adopt"

    for key in (
        "daily_budget_usd",
        "weekly_budget_usd",
        "monthly_budget_usd",
        "expensive_over_usd_per_pass",
    ):
        out[key] = max(0.0, _num(policy.get(key), out[key]))

    out["max_runs_per_day"] = max(
        0, int(_num(policy.get("max_runs_per_day"), out["max_runs_per_day"]))
    )
    # Phase 3: evidence gate — 0 disables it (run_optimize always allowed).
    out["min_new_traces"] = max(
        0, int(_num(policy.get("min_new_traces"), out["min_new_traces"]))
    )
    out["eval_repetitions"] = max(
        1, int(_num(policy.get("eval_repetitions"), out["eval_repetitions"]))
    )
    out["eval_repetitions_expensive"] = max(
        1,
        int(
            _num(
                policy.get("eval_repetitions_expensive"),
                out["eval_repetitions_expensive"],
            )
        ),
    )

    optimizer = str(policy.get("optimizer_model") or "").strip()
    if optimizer:
        out["optimizer_model"] = optimizer

    # Per-model: seed registered models with defaults, then overlay any
    # validated entries the file already carries (keeps user edits).
    per = dict(out["models"])
    incoming = policy.get("models")
    if isinstance(incoming, dict):
        for model, cfg in incoming.items():
            if not isinstance(cfg, dict):
                continue
            per[str(model)] = {
                "enabled": bool(cfg.get("enabled", True)),
                "priority": max(
                    1, int(_num(cfg.get("priority"), len(per) + 1 or 1))
                ),
                "run_cap_usd": max(
                    0.0, _num(cfg.get("run_cap_usd"), DEFAULT_RUN_CAP_USD)
                ),
                # Phase 3 staggering: this model is only considered on
                # scheduled cycles when its week slot matches (see
                # loop_engine.run_autopilot_once). 1 = every cycle.
                "interval_weeks": max(
                    1,
                    int(
                        _num(
                            cfg.get("interval_weeks"),
                            DEFAULT_INTERVAL_WEEKS,
                        )
                    ),
                ),
            }
    out["models"] = per
    return out


def load_policy(data_dir=None, models=None) -> dict:
    """Read ``<DATA_DIR>/loop_policy.json`` and normalize it. NEVER raises
    — a missing file reads as defaults, a corrupt file logs a warning and
    also reads as defaults."""
    try:
        path = policy_path(data_dir)
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raw = {}
    except (json.JSONDecodeError, ValueError):
        logger.warning("loop_policy.json corrupt — using defaults", exc_info=True)
        raw = {}
    return normalize(raw, models)


def save_policy(data_dir, policy, models=None) -> dict:
    """Normalize + atomically write the policy. Returns the normalized
    policy that was written (so callers render exactly what landed)."""
    normalized = normalize(policy, models)
    path = policy_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(path)
    return normalized
