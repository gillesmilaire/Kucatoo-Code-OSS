"""
Eval-exam run routes: list the bundled suites and launch eval runs
(run_evals.py) as background subprocesses from the Jobs page.

The CLI stays the single entry point — these routes never import its
internals, they spawn ``[sys.executable, run_evals.py, ...]`` with
``EVAL_MODEL_ID`` set, exactly like a terminal run. Reports land in
<DATA_DIR>/eval_runs/ and subprocess output in
<DATA_DIR>/eval_run_logs/<run_id>.log.

Run status lives in an in-memory registry (a restart loses it — the
reports on disk are the durable record). One concurrent run per
model+suite; a second start is refused with 409.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request

from model_harness.web.routes_common import BASE_DIR, get_harness

logger = logging.getLogger(__name__)

bp = Blueprint("eval_runs", __name__)

_SUITES_DIR = BASE_DIR / "model_harness" / "evals" / "suites"
_RUNNER_SCRIPT = BASE_DIR / "run_evals.py"
_VALID_SPLITS = ("visible", "heldout", "all")

# In-memory run registry, newest first. Entries:
# {run_id, model, suite, split, judge, status (running|done|failed),
#  started_at (iso), started_ts, ended_ts, pid, returncode, log_path,
#  progress_path, report_path, pass_rate, total_tokens, error_tail}
_RUNS: list[dict] = []
_LOCK = threading.Lock()

_LOG_TAIL_BYTES = 2048


def _data_dir() -> Path:
    """DATA_DIR from the app config, then env (same precedence as
    run_evals._data_dir)."""
    try:
        paths = current_app.config.get("STORAGE_PATHS") or {}
        if paths.get("data_dir"):
            return Path(paths["data_dir"])
    except RuntimeError:  # outside an app context (defensive)
        pass
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (BASE_DIR / "data")
    )


def _scan_suites() -> list[dict]:
    """List the bundled suites with task and per-split counts.

    Tasks without a split marker count as visible (same rule as
    dataset.load_suite_split)."""
    out = []
    if not _SUITES_DIR.is_dir():
        return out
    for path in sorted(_SUITES_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            tasks = data.get("tasks") or []
        except (OSError, json.JSONDecodeError):
            continue
        visible = sum(1 for t in tasks
                      if isinstance(t, dict)
                      and t.get("split") in (None, "visible"))
        heldout = sum(1 for t in tasks
                      if isinstance(t, dict) and t.get("split") == "heldout")
        splits = sorted(
            {t.get("split") or "visible" for t in tasks if isinstance(t, dict)})
        out.append({
            "name": path.name,
            "title": data.get("name") or path.stem,
            "n_tasks": len(tasks),
            "visible": visible,
            "heldout": heldout,
            "splits": splits,
        })
    return out


def _seed_from_tasks(tasks: list[dict]) -> dict:
    """Cold-start budget seeds from suite caps (mirrors the CLI's
    _seed_from_suite, kept local so the CLI is never imported)."""
    token_caps = [t["max_tokens"] for t in tasks if t.get("max_tokens")]
    step_caps = [t["max_steps"] for t in tasks if t.get("max_steps")]
    seeds: dict = {}
    if token_caps:
        seeds["seed_tokens_per_task"] = sum(token_caps) / len(token_caps)
    if step_caps:
        seeds.setdefault(
            "seed_tokens_per_task", sum(step_caps) / len(step_caps) * 2000)
        seeds["seed_seconds_per_task"] = sum(step_caps) / len(step_caps) * 10
    return seeds


def _latest_report(data_dir: Path, model_id: str) -> Path | None:
    """Newest report in <DATA_DIR>/eval_runs/ for the model, or None."""
    runs_dir = data_dir / "eval_runs"
    if not runs_dir.is_dir():
        return None
    matches = sorted(runs_dir.glob(f"*_{model_id}*.json"), reverse=True)
    return matches[0] if matches else None


def _attach_report(entry: dict, data_dir: Path) -> None:
    """Best-effort: fill report_path/pass_rate/total_tokens from the
    newest matching report on disk."""
    try:
        path = _latest_report(data_dir, entry["model"])
        if path is None:
            return
        entry["report_path"] = str(path)
        report = json.loads(path.read_text(encoding="utf-8"))
        entry["pass_rate"] = report.get("pass_rate")
        totals = report.get("totals") or {}
        entry["total_tokens"] = totals.get("tokens")
    except Exception:
        logger.warning("eval report attach failed", exc_info=True)


def _launch(cmd: list[str], env: dict, log_path: Path, cwd: Path):
    """Subprocess seam (tests monkeypatch this). Returns the Popen
    handle; the log file is opened here and handed to the child."""
    log_f = log_path.open("w", encoding="utf-8", errors="replace")
    try:
        proc = subprocess.Popen(
            cmd, env=env, cwd=str(cwd),
            stdout=log_f, stderr=subprocess.STDOUT,
        )
    except Exception:
        log_f.close()
        raise
    return proc, log_f


def _wait_for_run(entry: dict, proc, log_f, data_dir: Path) -> None:
    """Wait thread: reap the subprocess, finalize the registry entry."""
    try:
        returncode = proc.wait()
    except Exception:
        logger.warning("eval run %s wait failed", entry["run_id"],
                       exc_info=True)
        returncode = -1
    finally:
        try:
            log_f.close()
        except Exception:
            pass
        # The progress file is only meaningful while the run is live.
        try:
            Path(entry.get("progress_path") or "").unlink(missing_ok=True)
        except OSError:
            pass
    with _LOCK:
        entry["returncode"] = returncode
        entry["ended_ts"] = time.time()
        _attach_report(entry, data_dir)
        # run_evals exits 1 whenever any task fails (CI-gate semantics) —
        # that is NOT a run failure: a report on disk means the exam
        # completed. "failed" is reserved for crashed/missing-report runs.
        if returncode == 0 or entry.get("report_path"):
            entry["status"] = "done"
        else:
            entry["status"] = "failed"
        if returncode != 0:
            # Attach the log tail so genuine failures are diagnosable.
            try:
                log_path = Path(entry["log_path"])
                tail = log_path.read_bytes()[-_LOG_TAIL_BYTES:]
                entry["error_tail"] = tail.decode("utf-8", errors="replace")
            except OSError:
                pass


def _serialize(entry: dict) -> dict:
    out = {k: v for k, v in entry.items() if k != "started_ts"}
    end = entry.get("ended_ts") or time.time()
    out["elapsed_s"] = round(max(0.0, end - entry["started_ts"]), 1)
    return out


def _read_progress(entry: dict) -> dict | None:
    """Best-effort read of the runner's progress file for a running
    entry: {completed, total, passed, last_task, last_passed, ts}.
    Returns None when missing/partial (the atomic rename means a reader
    never sees a half-written file, but the poll can still race the
    final delete) — the UI simply shows elapsed-only until the next
    poll."""
    path = entry.get("progress_path")
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        completed = int(data["completed"])
        total = int(data["total"])
        if not (0 <= completed <= total):
            return None
        return {
            "completed": completed,
            "total": total,
            "passed": int(data.get("passed") or 0),
            "last_task": str(data.get("last_task") or ""),
            "last_passed": bool(data.get("last_passed")),
        }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


@bp.route("/api/eval/suites")
def api_eval_suites():
    return jsonify({"ok": True, "suites": _scan_suites()})


@bp.route("/api/eval/run", methods=["POST"])
def api_eval_run():
    body = request.get_json(silent=True) or {}
    model_id = str(body.get("model_id") or "").strip()
    if not model_id:
        return jsonify({"ok": False, "error": "model_id is required."}), 400
    harness = get_harness()
    registry = getattr(harness, "registry", {}) or {}
    cfg = registry.get(model_id)
    if cfg is None:
        return jsonify({"ok": False,
                        "error": f"Unknown model: {model_id!r}"}), 400

    suite_name = str(body.get("suite") or "").strip()
    suites = {s["name"]: s for s in _scan_suites()}
    suite = suites.get(suite_name)
    if suite is None:
        return jsonify({"ok": False,
                        "error": f"Unknown suite: {suite_name!r}"}), 400
    split = str(body.get("split") or "all").strip()
    if split not in _VALID_SPLITS:
        return jsonify({"ok": False,
                        "error": f"split must be one of {_VALID_SPLITS}."}), 400
    judge = bool(body.get("judge", False))
    budget_usd = body.get("budget_usd")
    if budget_usd is not None:
        try:
            budget_usd = float(budget_usd)
            if budget_usd < 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False, "error": "budget_usd must be a number >= 0."}), 400

    # Pre-flight budget estimate (same estimator + seeds as the CLI).
    from model_harness.evals import budget

    n_tasks = suite["n_tasks"] if split == "all" else suite[split]
    try:
        tasks = json.loads(
            (_SUITES_DIR / suite_name).read_text(encoding="utf-8")
        ).get("tasks") or []
    except (OSError, json.JSONDecodeError):
        tasks = []
    estimate = budget.estimate_run(
        model_id, f"suite:{suite['title']}", n_tasks,
        cost_per_1k_input=getattr(cfg, "cost_per_1k_input", None),
        cost_per_1k_output=getattr(cfg, "cost_per_1k_output", None),
        **_seed_from_tasks(tasks),
    )
    if budget_usd is not None and estimate["cost_usd"] > budget_usd:
        return jsonify({
            "ok": False,
            "error": (f"Estimated cost ${estimate['cost_usd']:.2f} exceeds "
                      f"the budget cap ${budget_usd:.2f}; not starting."),
            "estimate": estimate,
        }), 409

    with _LOCK:
        for run in _RUNS:
            if (run["status"] == "running"
                    and run["model"] == model_id
                    and run["suite"] == suite_name):
                return jsonify({
                    "ok": False,
                    "error": (f"An eval run for {model_id} on {suite_name} "
                              "is already running."),
                }), 409

    data_dir = _data_dir()
    log_dir = data_dir / "eval_run_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    run_id = (time.strftime("%Y%m%d_%H%M%S", time.gmtime())
              + "_" + uuid.uuid4().hex[:8])
    log_path = log_dir / f"{run_id}.log"

    env = dict(os.environ)
    env["EVAL_MODEL_ID"] = model_id
    # Unbuffered child stdio: per-task progress lines must reach the run
    # log as they happen, not in one block-buffered flush at exit.
    env["PYTHONUNBUFFERED"] = "1"
    progress_path = log_dir / f"{run_id}.progress.json"
    cmd = [sys.executable, str(_RUNNER_SCRIPT),
           "--suite", str(_SUITES_DIR / suite_name),
           "--split", split,
           "--judge" if judge else "--no-judge",
           # Per-task progress JSON the runner overwrites after each
           # task; /api/eval/runs reads it for the spinner's task count.
           "--progress-file", str(progress_path)]
    entry = {
        "run_id": run_id,
        "model": model_id,
        "suite": suite_name,
        "split": split,
        "judge": judge,
        "status": "running",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "started_ts": time.time(),
        "ended_ts": None,
        "pid": None,
        "returncode": None,
        "log_path": str(log_path),
        "progress_path": str(progress_path),
        "report_path": None,
        "pass_rate": None,
        "total_tokens": None,
    }
    try:
        proc, log_f = _launch(cmd, env, log_path, BASE_DIR)
    except Exception as exc:
        logger.warning("eval run launch failed", exc_info=True)
        return jsonify({"ok": False,
                        "error": f"Could not start run: {exc}"[:300]}), 500
    entry["pid"] = getattr(proc, "pid", None)
    with _LOCK:
        _RUNS.insert(0, entry)
    threading.Thread(
        target=_wait_for_run, args=(entry, proc, log_f, data_dir),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "run": _serialize(entry),
                    "estimate": estimate})


@bp.route("/api/eval/runs")
def api_eval_runs():
    with _LOCK:
        # Refresh report data for finished runs that lack it (report may
        # have landed after the waiter finalized, e.g. slow disk).
        data_dir = _data_dir()
        for entry in _RUNS:
            if entry["status"] == "done" and entry.get("pass_rate") is None:
                _attach_report(entry, data_dir)
        entries = []
        for entry in _RUNS:
            serialized = _serialize(entry)
            # Live task counts for the spinner badge come from the
            # runner's progress file, only while the run is active.
            if serialized["status"] == "running":
                progress = _read_progress(entry)
                if progress is not None:
                    serialized["progress"] = progress
            entries.append(serialized)
    return jsonify({"ok": True, "runs": entries})
