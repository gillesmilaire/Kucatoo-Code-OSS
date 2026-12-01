"""
Budget estimator with experience (EMA) updates — Stage A of the
model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md §5).

Before an eval pass or optimization campaign runs, estimate its
token/cost/time budget; after every run, record the actuals so the
estimate converges on reality.

Store: ``<DATA_DIR>/budget_estimates.json`` (override the directory with
the ``BUDGET_ESTIMATES_DIR`` env var, used by tests), keyed by
``(model_id, task_kind)`` where task_kind is a suite name or
``"suite:<name>"``.

Model per key: exponential moving averages (α = 0.3) of observed tokens,
steps, and wall-clock seconds **per task**; cost is derived from the token
estimate × the model's ``ProviderConfig.cost_per_1k_*`` rates (a 50/50
input/output blend unless the caller passes explicit rates).

Safety factor: 1.5 initially, decaying toward a 1.1 floor as observations
accumulate (``max(1.1, 1.5 - 0.04 × observations)``), but never below 1.3
until at least 10 observations exist (per spec). Cold start (no
observations): seeded per-task values from the caller (suite caps) or a
conservative constant, safety factor 2.0, ``calibrated=False``.

Calibration: every recorded run also stores the estimate-vs-actual token
ratio (estimate ÷ actual; 1.0 = perfect) for the estimate made just
before that run, keeping the last 20 per key.
``calibration_report()`` summarizes the mean ratio over recent runs.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

ALPHA = 0.3
SAFETY_START = 1.5
SAFETY_FLOOR = 1.1
SAFETY_DECAY_PER_OBS = 0.04
SAFETY_MIN_OBS_FOR_BELOW_1_3 = 10
SAFETY_COLD_START = 2.0
CALIBRATION_WINDOW = 20
# Cold-start fallback when the caller has no suite caps to seed from
# (roughly one modest agent task).
DEFAULT_SEED_TOKENS_PER_TASK = 20_000
DEFAULT_SEED_SECONDS_PER_TASK = 60.0

_STORE_FILENAME = "budget_estimates.json"


def _store_path() -> Path:
    override = os.environ.get("BUDGET_ESTIMATES_DIR")
    if override:
        base = Path(override)
    else:
        base = Path(
            os.environ.get("DATA_DIR")
            or os.environ.get("HARNESS_DATA_DIR")
            or "data"
        )
    return base / _STORE_FILENAME


def _key(model_id: str, task_kind: str) -> str:
    return f"{model_id}|{task_kind}"


def _load_store() -> dict:
    path = _store_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_store(store: dict) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(store, indent=2, sort_keys=True), encoding="utf-8"
    )


def _safety_factor(observations: int) -> float:
    if observations <= 0:
        return SAFETY_COLD_START
    factor = max(SAFETY_FLOOR, SAFETY_START - SAFETY_DECAY_PER_OBS * observations)
    if observations < SAFETY_MIN_OBS_FOR_BELOW_1_3:
        factor = max(factor, 1.3)
    return factor


def _entry(model_id: str, task_kind: str) -> Optional[dict]:
    entry = _load_store().get(_key(model_id, task_kind))
    return entry if isinstance(entry, dict) else None


def estimate_run(
    model_id: str,
    task_kind: str,
    n_tasks: int,
    *,
    cost_per_1k_input: Optional[float] = None,
    cost_per_1k_output: Optional[float] = None,
    seed_tokens_per_task: Optional[float] = None,
    seed_seconds_per_task: Optional[float] = None,
) -> dict:
    """Estimate tokens/cost/time for a run of ``n_tasks`` tasks.

    Cost rates default to a 50/50 input/output blend of the model's
    ProviderConfig rates when not passed explicitly. Cold start (no
    observations for this key) seeds from ``seed_tokens_per_task`` /
    ``seed_seconds_per_task`` (e.g. suite caps) or conservative constants,
    with safety 2.0 and ``calibrated=False``.
    """
    entry = _entry(model_id, task_kind)
    observations = int(entry.get("observations", 0)) if entry else 0
    calibrated = observations > 0

    if calibrated:
        tokens_per_task = float(entry["ema_tokens_per_task"])
        seconds_per_task = float(entry["ema_seconds_per_task"])
    else:
        tokens_per_task = float(
            seed_tokens_per_task or DEFAULT_SEED_TOKENS_PER_TASK
        )
        seconds_per_task = float(
            seed_seconds_per_task or DEFAULT_SEED_SECONDS_PER_TASK
        )

    safety = _safety_factor(observations)
    tokens = tokens_per_task * n_tasks * safety
    seconds = seconds_per_task * n_tasks * safety

    if cost_per_1k_input is None or cost_per_1k_output is None:
        cfg_in, cfg_out = _config_cost_rates(model_id)
        if cost_per_1k_input is None:
            cost_per_1k_input = cfg_in
        if cost_per_1k_output is None:
            cost_per_1k_output = cfg_out
    # Assume an even input/output split of total tokens.
    cost = tokens / 1000.0 * (cost_per_1k_input + cost_per_1k_output) / 2.0

    return {
        "tokens": tokens,
        "cost_usd": cost,
        "seconds": seconds,
        "safety_factor": safety,
        "observations": observations,
        "calibrated": calibrated,
    }


def record_run(
    model_id: str,
    task_kind: str,
    n_tasks: int,
    total_tokens: float,
    total_steps: float,
    seconds: float,
    *,
    estimated_tokens: Optional[float] = None,
) -> None:
    """Record actuals from a finished run; EMA-update the estimates.

    ``estimated_tokens`` is the estimate made just before this run; when
    given, the estimate-vs-actual ratio is appended to the calibration
    window (last 20 kept).
    """
    if n_tasks <= 0:
        return
    store = _load_store()
    key = _key(model_id, task_kind)
    entry = store.get(key) or {"observations": 0, "calibration_ratios": []}

    obs = int(entry.get("observations", 0))
    per_task = {
        "ema_tokens_per_task": total_tokens / n_tasks,
        "ema_steps_per_task": total_steps / n_tasks,
        "ema_seconds_per_task": seconds / n_tasks,
    }
    if obs > 0:
        for field, value in per_task.items():
            if field in entry:
                per_task[field] = ALPHA * value + (1 - ALPHA) * float(entry[field])
    entry.update(per_task)
    entry["observations"] = obs + 1
    entry["last_run"] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_tasks": n_tasks,
        "total_tokens": total_tokens,
        "total_steps": total_steps,
        "seconds": seconds,
    }
    if estimated_tokens and total_tokens > 0:
        ratios = list(entry.get("calibration_ratios") or [])
        ratios.append(estimated_tokens / total_tokens)
        entry["calibration_ratios"] = ratios[-CALIBRATION_WINDOW:]

    store[key] = entry
    _save_store(store)


def calibration_report(model_id: Optional[str] = None) -> dict:
    """Summarize estimate-vs-actual ratios over recent runs.

    Returns ``{entries: {key: {observations, mean_ratio, runs}},
    mean_ratio}`` — a ratio of 1.0 means estimates matched actuals; > 1
    means overestimating. ``model_id`` filters to one model's keys.
    """
    store = _load_store()
    entries: dict[str, dict] = {}
    all_ratios: list[float] = []
    for key, entry in store.items():
        if not isinstance(entry, dict):
            continue
        entry_model, _, _ = key.partition("|")
        if model_id is not None and entry_model != model_id:
            continue
        ratios = [r for r in (entry.get("calibration_ratios") or [])
                  if isinstance(r, (int, float))]
        if not ratios:
            continue
        entries[key] = {
            "observations": int(entry.get("observations", 0)),
            "runs": len(ratios),
            "mean_ratio": sum(ratios) / len(ratios),
        }
        all_ratios.extend(ratios)
    return {
        "entries": entries,
        "mean_ratio": (sum(all_ratios) / len(all_ratios)) if all_ratios else None,
    }


def _config_cost_rates(model_id: str) -> tuple[float, float]:
    """cost_per_1k_input/output from the default ProviderConfig presets.

    Retired API names (``ProviderConfig.aliases``) resolve to their
    canonical entry, so a legacy id estimates at the real rates instead
    of the generic fallback.
    """
    try:
        from model_harness.core.config import DEFAULT_PROVIDERS

        for cfg in DEFAULT_PROVIDERS:
            if cfg.model_id == model_id or model_id in getattr(
                cfg, "aliases", ()
            ):
                return cfg.cost_per_1k_input, cfg.cost_per_1k_output
    except Exception:  # pragma: no cover - defensive; rates are cosmetic
        logger.debug("cost rate lookup failed for %s", model_id)
    return 0.001, 0.002
