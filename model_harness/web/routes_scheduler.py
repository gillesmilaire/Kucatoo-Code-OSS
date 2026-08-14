"""
Schedule management routes: list/create/update/delete/trigger schedules
on the harness's workflow scheduler, plus the wiki-update diff history.

The scheduler engine persists schedules to <DATA_DIR>/schedules/*.json;
these routes are the GUI's (the /jobs page) control surface over it.
The engine's cron matcher is minimal, so the API is interval-based:
``interval_seconds`` is the canonical frequency field.
"""

from __future__ import annotations

import logging
import json
import re
import threading
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import BASE_DIR, get_harness

logger = logging.getLogger(__name__)

bp = Blueprint("schedules", __name__)

_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


def _scheduler():
    """The harness's scheduling engine, or None (503 at the call site).

    The factory wires the WorkflowScheduler facade; the schedule CRUD
    surface lives on its composed engine.
    """
    ws = getattr(get_harness(), "workflow_scheduler", None)
    return getattr(ws, "engine", ws) if ws is not None else None


def _no_scheduler():
    return jsonify({"ok": False, "error": "Workflow scheduler not wired."}), 503


def _merge_initial_vars(schedule, patch):
    """Shallow-merge a validated string->scalar patch into
    ``schedule.initial_vars``. ``None``/empty-string values remove the key
    (so the UI can clear a var). Returns an error message, or None on
    success — validation runs fully before anything is applied."""
    if not isinstance(patch, dict):
        return "initial_vars must be a JSON object."
    if len(patch) > 20:
        return "initial_vars accepts at most 20 keys."
    for key, value in patch.items():
        if not isinstance(key, str) or not key:
            return "initial_vars keys must be non-empty strings."
        if value is None or value == "":
            continue
        if not isinstance(value, (str, int, float, bool)):
            return f"initial_vars[{key!r}] must be a scalar value."
        if len(str(value)) > 200:
            return f"initial_vars[{key!r}] exceeds 200 characters."
    for key, value in patch.items():
        if value is None or value == "":
            schedule.initial_vars.pop(key, None)
        else:
            schedule.initial_vars[key] = str(value)
    return None


def _write_wiki_diff(execution_id: str = "") -> None:
    """Best-effort post-run diff for wiki-update (fail-open)."""
    try:
        from model_harness.workflow.wiki_job import write_update_diff
        write_update_diff(execution_id=execution_id)
    except Exception:
        logger.warning("wiki-update diff write failed", exc_info=True)


@bp.route("/api/schedules")
def api_schedules_list():
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    out = [s.to_dict() for s in ws._schedules.values()]
    out.sort(key=lambda s: s["id"])
    return jsonify({"ok": True, "schedules": out})


@bp.route("/api/workflows/definitions")
def api_workflow_definitions():
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    out = [
        {"id": w.id, "name": w.name or w.id,
         "description": getattr(w, "description", "")}
        for w in ws._workflows.values()
    ]
    out.sort(key=lambda w: w["id"])
    return jsonify({"ok": True, "workflows": out})


@bp.route("/api/schedules", methods=["POST"])
def api_schedules_create():
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    from model_harness.workflow.dtos import Schedule, TriggerType

    body = request.get_json(silent=True) or {}
    workflow_id = str(body.get("workflow_id") or "").strip()
    if workflow_id not in ws._workflows:
        return jsonify({"ok": False,
                        "error": f"Unknown workflow: {workflow_id!r}"}), 400
    sid = str(body.get("id") or f"{workflow_id}-job").strip()
    if not _ID_RE.match(sid):
        return jsonify({"ok": False, "error": f"Bad schedule id: {sid!r}"}), 400
    if sid in ws._schedules:
        return jsonify({"ok": False,
                        "error": f"Schedule '{sid}' already exists."}), 409
    try:
        interval = max(60, int(body.get("interval_seconds") or 0))
    except (TypeError, ValueError):
        return jsonify(
            {"ok": False, "error": "interval_seconds must be an integer >= 60."}
        ), 400

    schedule = Schedule(
        id=sid,
        workflow_id=workflow_id,
        trigger_type=TriggerType.INTERVAL,
        interval_seconds=interval,
        model_id=str(body.get("model_id") or "").strip(),
        enabled=bool(body.get("enabled", True)),
    )
    ws.add_schedule(schedule)
    return jsonify({"ok": True, "schedule": schedule.to_dict()})


@bp.route("/api/schedules/<sid>", methods=["PATCH"])
def api_schedules_update(sid):
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    schedule = ws._schedules.get(sid)
    if schedule is None:
        return jsonify({"ok": False, "error": f"Unknown schedule: {sid!r}"}), 404
    body = request.get_json(silent=True) or {}
    if "enabled" in body:
        schedule.enabled = bool(body["enabled"])
    if "model_id" in body:
        schedule.model_id = str(body["model_id"] or "").strip()
    if "interval_seconds" in body:
        try:
            interval = max(60, int(body["interval_seconds"]))
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False,
                 "error": "interval_seconds must be an integer >= 60."}
            ), 400
        schedule.interval_seconds = interval
        # Retimed: next run counts from now, not from the old schedule.
        schedule.next_run = ws._next_run_time(schedule) \
            if hasattr(ws, "_next_run_time") else schedule.next_run
    if "initial_vars" in body:
        err = _merge_initial_vars(schedule, body["initial_vars"])
        if err:
            return jsonify({"ok": False, "error": err}), 400
    ws._persist_schedule(schedule)
    return jsonify({"ok": True, "schedule": schedule.to_dict()})


@bp.route("/api/schedules/<sid>", methods=["DELETE"])
def api_schedules_delete(sid):
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    schedule = ws._schedules.pop(sid, None)
    if schedule is None:
        return jsonify({"ok": False, "error": f"Unknown schedule: {sid!r}"}), 404
    persisted = ws.storage_path / f"{sid}.json"
    try:
        persisted.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete %s: %s", persisted, exc)
    return jsonify({"ok": True})


@bp.route("/api/schedules/<sid>/run", methods=["POST"])
def api_schedules_run(sid):
    """Trigger one immediate execution of a schedule's workflow."""
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    schedule = ws._schedules.get(sid)
    if schedule is None:
        return jsonify({"ok": False, "error": f"Unknown schedule: {sid!r}"}), 404
    workflow = ws._workflows.get(schedule.workflow_id)
    if workflow is None:
        return jsonify({"ok": False,
                        "error": f"Workflow '{schedule.workflow_id}' missing."}), 404
    # profile-loop is driven by the autopilot engine, not a bare workflow
    # run — point at the cockpit button instead of running the placeholder.
    if schedule.workflow_id == "profile-loop":
        return jsonify({"ok": False,
                        "error": "Use the 'Run autopilot now' button on the "
                                 "Model loop bar to drive the loop."}), 409

    from model_harness.web.runtime import run as harness_run
    try:
        initial_vars = dict(schedule.initial_vars)
        if schedule.model_id:
            initial_vars.setdefault("model_id", schedule.model_id)
        # profile-optimize: deterministic diagnosis pre-step (same as the
        # scheduled path in scheduler._trigger_workflow).
        if schedule.workflow_id == "profile-optimize":
            from model_harness.workflow.profile_job import prepare_run_vars
            initial_vars = prepare_run_vars(
                str(Path(ws.storage_path).parent), initial_vars)
        ctx = harness_run(
            ws.executor.execute(
                workflow,
                initial_vars=initial_vars,
                triggered_by=f"manual:{sid}",
            ),
            timeout=float(workflow.timeout_minutes or 60) * 60 + 60,
        )
        status = ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status)
        # Per-run cost tracking (fail-open — never fails the run).
        try:
            from model_harness.workflow.job_runs import record_job_run
            record_job_run(
                ctx,
                schedule_id=sid,
                initial_vars=initial_vars,
                data_dir=str(Path(ws.storage_path).parent),
            )
        except Exception:
            logger.warning("job-run cost record failed", exc_info=True)
        # Only successful runs leave a diff artifact (failed/cancelled
        # runs produced no wiki changes worth recording).
        if schedule.workflow_id == "wiki-update" and status == "completed":
            _write_wiki_diff(getattr(ctx, "execution_id", ""))
        # profile-optimize: deterministic proposal writer — the agent
        # returns the proposal as marked output (its file tools are
        # workspace-scoped and cannot reach docs/plan/profile-proposals),
        # this post-step persists it. Must run BEFORE the eval hook,
        # which reads the patch file. The written artifact's basename is
        # returned to the UI so "completed" never masks a parse failure
        # (an .error.md artifact means NO proposal landed).
        proposal_written = None
        if schedule.workflow_id == "profile-optimize" and status == "completed":
            try:
                from model_harness.workflow.profile_job import (
                    write_proposal_from_output,
                )
                step_out = (getattr(ctx, "step_results", {}) or {}).get(
                    "propose", {})
                written = write_proposal_from_output(
                    initial_vars,
                    step_out.get("output_full") or step_out.get("output"))
                proposal_written = (
                    Path(written).name if written is not None else None)
            except Exception:
                logger.warning(
                    "profile-optimize proposal write failed", exc_info=True)
        # profile-optimize: optional auto-evaluation of the proposal patch
        # (toggle-gated, fail-open — same as the scheduled path).
        if schedule.workflow_id == "profile-optimize" and status == "completed":
            try:
                from model_harness.workflow.profile_job import (
                    maybe_evaluate_proposal,
                )
                maybe_evaluate_proposal(initial_vars)
            except Exception:
                logger.warning(
                    "profile-optimize proposal eval failed", exc_info=True)
        payload = {"ok": status == "completed", "status": status}
        if schedule.workflow_id == "profile-optimize":
            payload["proposal"] = proposal_written
        return jsonify(payload)
    except Exception as exc:
        logger.warning("Manual run of '%s' failed", sid, exc_info=True)
        return jsonify({"ok": False, "error": str(exc)[:300]}), 500


@bp.route("/api/job-runs")
def api_job_runs():
    """Paginated per-run cost log for the Jobs page "Run costs" section.

    Query params: ``page`` (1-based), ``page_size`` (1..100),
    ``period`` (all|day|week|month|year — rolling windows ending now,
    see workflow/job_runs.py). Subtotals are computed over ALL loaded
    records (not the page). Fail-open on a missing/corrupt log.
    """
    from model_harness.workflow import job_runs as jr

    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.args.get("page_size", 25))
    except (TypeError, ValueError):
        page_size = 25
    page_size = min(max(page_size, 1), 100)
    period = str(request.args.get("period", "all"))

    ws = _scheduler()
    data_dir = str(Path(ws.storage_path).parent) if ws is not None else None
    runs = jr.load_job_runs(data_dir)
    subs = jr.subtotals(runs)
    filtered = jr.filter_period(runs, period)
    total = len(filtered)
    start = (page - 1) * page_size
    return jsonify({
        "ok": True,
        "runs": filtered[start:start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "subtotals": subs,
    })


# ── Model-loop status (Jobs page "Model loop" section) ─────────────

# The optimization loop's exam suite; its ``version`` stamps baselines.
_FLASH_OPT_SUITE = (
    BASE_DIR / "model_harness" / "evals" / "suites" / "flash_opt_suite.json"
)

# Reports written before suite_version was recorded read as this version.
_LEGACY_SUITE_VERSION = "1.0"

# Card order: actionable kinds first, "wait" last (tiebreak: model id).
_ACTION_PRIORITY = {
    "adopt": 0, "evaluate": 1, "run_optimize": 2, "run_baseline": 3,
    "wait": 4,
}


def _suite_version_current(suite_path) -> "str | None":
    try:
        data = json.loads(Path(suite_path).read_text(encoding="utf-8"))
    except Exception:
        return None
    version = data.get("version")
    return str(version) if version is not None else None


def _scan_baselines(data_dir, model: str) -> "tuple[dict | None, int]":
    """(last_baseline, run_count) from <DATA_DIR>/eval_runs/*_<model>*.json.

    Filenames are ``<stamp>_<model>[_profilev<N>].json`` (see
    evals/report.py save_eval_report); the stamp must sit right before
    the model id so ``foo-<model>`` files never count as ``<model>``
    runs. Reports that predate suite_version recording read as
    ``_LEGACY_SUITE_VERSION``."""
    if data_dir is None:
        return None, 0
    runs_dir = Path(data_dir) / "eval_runs"
    if not runs_dir.is_dir():
        return None, 0
    name_re = re.compile(
        r"^(\d{8})_(\d{6})_" + re.escape(model)
        + r"(?:_profilev\d+)?\.json$")
    runs = []
    for path in sorted(runs_dir.iterdir(), reverse=True):
        m = name_re.match(path.name)
        if not (path.is_file() and m):
            continue
        pass_rate, suite_version = None, _LEGACY_SUITE_VERSION
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            pass_rate = report.get("pass_rate")
            if report.get("suite_version") is not None:
                suite_version = str(report["suite_version"])
        except Exception:
            pass
        d, t = m.group(1), m.group(2)
        ts = (f"{d[:4]}-{d[4:6]}-{d[6:8]}T{t[:2]}:{t[2:4]}:{t[4:6]}Z")
        runs.append({"ts": ts, "pass_rate": pass_rate,
                     "suite_version": suite_version})
    return (runs[0] if runs else None), len(runs)


def _adopted_patches(data_dir) -> set:
    """Patch basenames already adopted (best-effort, fail-open)."""
    adopted = set()
    if data_dir is None:
        return adopted
    try:
        log = Path(data_dir) / "profile_adoptions" / "adoptions.jsonl"
        if log.is_file():
            for line in log.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("patch_file"):
                    adopted.add(rec["patch_file"])
    except Exception:
        return set()
    return adopted


def _dismissed_patches(data_dir) -> dict:
    """Patch basenames currently in limbo -> dismissal reason.

    Limbo (profile_adoptions/dismissals.jsonl) keeps a patch's artifacts
    on disk but removes it from the pending queue: last record per name
    wins ({"dismissed": false} re-activates). Fail-open."""
    dismissed: dict[str, str] = {}
    if data_dir is None:
        return dismissed
    try:
        log = Path(data_dir) / "profile_adoptions" / "dismissals.jsonl"
        if log.is_file():
            for line in log.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                name = rec.get("name")
                if not name:
                    continue
                if rec.get("dismissed"):
                    dismissed[name] = rec.get("reason") or ""
                else:
                    dismissed.pop(name, None)
    except Exception:
        return {}
    return dismissed


def _patch_names_for_model(model: str, proposals_dir=None) -> list:
    """``.patch.json`` basenames for ``model`` (newest first).
    Patch basenames: ``<stamp>-<model>.patch.json``."""
    proposals_dir = Path(proposals_dir or _PROPOSALS_DIR)
    if not proposals_dir.is_dir():
        return []
    return sorted(
        (p.name for p in proposals_dir.iterdir()
         if p.is_file() and p.name.endswith(".patch.json")
         and "-" in p.name
         and p.name.split("-", 1)[1][: -len(".patch.json")] == model),
        reverse=True)


def _pending_patch(model: str, proposals_dir, adopted: set,
                   dismissed: dict | None = None) -> "dict | None":
    """Newest non-adopted, non-dismissed patch for ``model`` with
    status/verdict, or None. Patch basenames: ``<stamp>-<model>.patch.json``."""
    dismissed = dismissed or {}
    proposals_dir = Path(proposals_dir)
    if not proposals_dir.is_dir():
        return None
    names = {p.name for p in proposals_dir.iterdir() if p.is_file()}
    for name in _patch_names_for_model(model, proposals_dir):
        if name in dismissed:
            continue
        stem = name[: -len(".patch.json")]
        verdict, reason, status = _patch_verdict(
            name, stem + ".eval.json", names, adopted)
        if status != "adopted":
            return {"name": name, "status": status, "verdict": verdict,
                    "verdict_reason": reason}
    return None


def _has_patch_on_record(model: str, proposals_dir) -> bool:
    proposals_dir = Path(proposals_dir)
    if not proposals_dir.is_dir():
        return False
    return any(
        p.is_file() and p.name.endswith(".patch.json") and "-" in p.name
        and p.name.split("-", 1)[1][: -len(".patch.json")] == model
        for p in proposals_dir.iterdir())


def _next_action(stage, pending, last_baseline, suite_current) -> dict:
    """Deterministic next step for one model's card."""
    if (last_baseline is not None and suite_current is not None
            and last_baseline["suite_version"] != suite_current):
        return {"kind": "run_baseline", "label": "Run baseline",
                "reason": "suite changed since last baseline "
                          f"(was v{last_baseline['suite_version']}, "
                          f"now v{suite_current})"}
    if stage == "unprofiled":
        return {"kind": "run_baseline", "label": "Run baseline",
                "reason": "no baseline run on record"}
    if stage == "baseline":
        return {"kind": "run_optimize", "label": "Run optimizer",
                "reason": "baseline on record but no profile yet — "
                          "run profile-optimize"}
    if pending is not None:
        if pending["verdict"] == "pending":
            return {"kind": "evaluate", "label": "Evaluate patch",
                    "reason": "pending patch has no usable evaluation — "
                              "run profile-optimize with auto-evaluate"}
        if pending["verdict"] == "adopt":
            return {"kind": "adopt", "label": "Adopt patch",
                    "reason": "evaluation gates pass — adopt the patch, "
                              "then iterate after ~1 week of new traces"}
        return {"kind": "wait", "label": "",
                "reason": "patch rejected — iterate after ~1 week of "
                          "new traces"}
    return {"kind": "wait", "label": "",
            "reason": "profile up to date — next iteration after ~1 "
                      "week of new traces"}


def _loop_status_cards(models, data_dir, proposals_dir, suite_path
                       ) -> list[dict]:
    """One card per registered model. Models with no loop evidence are
    included as 'unprofiled' — the dashboard exists precisely to show
    which models haven't started the loop. Deterministic — no LLM."""
    from model_harness.core import profiles

    suite_current = _suite_version_current(suite_path)
    adopted = _adopted_patches(data_dir)
    dismissed = _dismissed_patches(data_dir)
    cards = []
    for model in models:
        profile_file = profiles.profiles_dir() / f"{model}.json"
        has_profile = profile_file.is_file()
        last_baseline, baseline_runs = _scan_baselines(data_dir, model)
        pending = _pending_patch(model, proposals_dir, adopted, dismissed)
        if not (has_profile or baseline_runs or pending is not None
                or _has_patch_on_record(model, proposals_dir)):
            stage = "unprofiled"
        elif not has_profile and baseline_runs == 0:
            stage = "unprofiled"
        elif pending is not None:
            # A pending patch outranks a missing profile: a never-adopted
            # model (no live profile file) still has a proposal awaiting
            # evaluation — classifying it "baseline" would keep suggesting
            # "Run optimizer" no matter how many patches it has.
            stage = "proposed"
        elif not has_profile:
            stage = "baseline"
        else:
            stage = "optimized"
        cards.append({
            "model": model,
            "profile_version": profiles.get_version(model),
            "stage": stage,
            "suite_version_current": suite_current,
            "evidence": {"last_baseline": last_baseline,
                         "baseline_runs": baseline_runs},
            "pending_patch": pending,
            "next_action": _next_action(
                stage, pending, last_baseline, suite_current),
        })
    cards.sort(key=lambda c: (
        _ACTION_PRIORITY.get(c["next_action"]["kind"], 99), c["model"]))
    return cards


@bp.route("/api/profile-loop/status")
def api_profile_loop_status():
    """Per-model optimization-loop state + one next action per model,
    for the Jobs page "Model loop" section."""
    harness = get_harness()
    models = sorted((getattr(harness, "registry", None) or {}).keys())
    ws = _scheduler()
    data_dir = Path(ws.storage_path).parent if ws is not None else None
    cards = _loop_status_cards(models, data_dir, _PROPOSALS_DIR,
                               _FLASH_OPT_SUITE)
    return jsonify({"ok": True, "models": cards})


def _loop_models_and_data_dir():
    """Sorted model ids from the registry + the scheduler's data dir, for
    the loop policy + autopilot routes."""
    harness = get_harness()
    models = sorted((getattr(harness, "registry", None) or {}).keys())
    ws = _scheduler()
    data_dir = (
        str(Path(ws.storage_path).parent) if ws is not None else None
    )
    return models, data_dir


@bp.route("/api/loop/policy")
def api_loop_policy_get():
    """The loop policy + computed spend readouts (daily/weekly/monthly
    spent from job_runs.jsonl) so the cockpit bar can render
    "$3.10 / $20". Policy is normalized on read so newly-registered
    models appear with defaults."""
    from model_harness.workflow import job_runs as jr
    from model_harness.workflow import loop_policy

    models, data_dir = _loop_models_and_data_dir()
    policy = loop_policy.load_policy(data_dir, models=models)
    spent = {}
    if data_dir is not None:
        subs = jr.subtotals(jr.load_job_runs(data_dir))
        spent = {
            "daily": subs["day"]["cost_usd"],
            "weekly": subs["week"]["cost_usd"],
            "monthly": subs["month"]["cost_usd"],
        }
    return jsonify({"ok": True, "policy": policy, "spent": spent})


@bp.route("/api/loop/policy", methods=["PATCH"])
def api_loop_policy_patch():
    """Update the loop policy (merge-validate-save). Accepts a partial
    patch: autonomy, budgets, max_runs_per_day, optimizer_model, eval
    knobs, and/or per-model {enabled, priority, run_cap_usd}. Returns
    the saved, normalized policy."""
    from model_harness.workflow import loop_policy

    models, data_dir = _loop_models_and_data_dir()
    if data_dir is None:
        return _no_scheduler()
    body = request.get_json(silent=True) or {}
    current = loop_policy.load_policy(data_dir, models=models)
    # Shallow-merge scalars + per-model overlay so a PATCH can change one
    # field without resending the whole policy.
    merged = dict(current)
    for key in (
        "autonomy",
        "daily_budget_usd",
        "weekly_budget_usd",
        "monthly_budget_usd",
        "max_runs_per_day",
        "min_new_traces",
        "optimizer_model",
        "eval_repetitions",
        "eval_repetitions_expensive",
        "expensive_over_usd_per_pass",
    ):
        if key in body:
            merged[key] = body[key]
    if isinstance(body.get("models"), dict):
        per = dict(current.get("models") or {})
        for model, cfg in body["models"].items():
            if not isinstance(cfg, dict):
                continue
            base = dict(per.get(model, {}))
            base.update(cfg)
            per[model] = base
        merged["models"] = per
    saved = loop_policy.save_policy(data_dir, merged, models=models)
    return jsonify({"ok": True, "policy": saved})


# ── Autopilot runs ("Run autopilot now") ───────────────────────────────
# A small in-memory registry of cycles (newest first), mirroring the eval
# runner's _RUNS pattern. One cycle spans many subprocess runs, so it runs
# in a background thread; status is polled via GET /api/loop/runs. Lost on
# restart (the summary artifact on disk is the durable record).
_LOOP_RUNS: list[dict] = []
_LOOP_LOCK = threading.Lock()


def _autopilot_thread(entry, scheduler, data_dir, policy):
    from model_harness.workflow.loop_runner import run_autopilot_real

    try:
        entry["results"] = run_autopilot_real(
            scheduler=scheduler, data_dir=data_dir, policy=policy)
        entry["status"] = "done"
    except Exception as exc:
        logger.warning("autopilot cycle failed", exc_info=True)
        entry["status"] = "failed"
        entry["error"] = str(exc)[:300]
    finally:
        entry["ended_at"] = datetime.utcnow().isoformat(
            timespec="seconds") + "Z"


@bp.route("/api/loop/run", methods=["POST"])
def api_loop_run():
    """Run one autopilot cycle now (human-triggered — works in any
    autonomy mode; the autonomy setting only gates the *scheduled* weekly
    run). Refuses if a cycle is already in flight. Returns 202 + run_id;
    poll GET /api/loop/runs for progress."""
    ws = _scheduler()
    if ws is None:
        return _no_scheduler()
    models, data_dir = _loop_models_and_data_dir()
    if data_dir is None:
        return _no_scheduler()
    from model_harness.workflow import loop_policy

    policy = loop_policy.load_policy(data_dir, models=models)
    with _LOOP_LOCK:
        if any(r["status"] == "running" for r in _LOOP_RUNS):
            return jsonify({"ok": False,
                            "error": "An autopilot cycle is already running."}), 409
        run_id = (datetime.utcnow().strftime("%Y%m%d_%H%M%S")
                  + "_autopilot")
        entry = {
            "run_id": run_id,
            "status": "running",
            "started_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "ended_at": None,
            "results": [],
            "error": None,
        }
        _LOOP_RUNS.insert(0, entry)
    threading.Thread(
        target=_autopilot_thread,
        args=(entry, ws, data_dir, policy),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "run_id": run_id}), 202


@bp.route("/api/loop/runs")
def api_loop_runs():
    """Newest-first autopilot cycle statuses for the cockpit badge /
    per-card progress polling."""
    with _LOOP_LOCK:
        out = [dict(r) for r in list(_LOOP_RUNS)[:20]]
    return jsonify({"ok": True, "runs": out})


@bp.route("/api/loop/history")
def api_loop_history():
    """Past autopilot cycles from the ``<stamp>-autopilot.json`` summary
    artifacts in the proposals dir (newest first, capped at 50) — the
    durable "what did the loop do" record. Fail-open on corrupt files."""
    out = []
    try:
        paths = sorted(_PROPOSALS_DIR.glob("*-autopilot.json"),
                       reverse=True)[:50]
    except OSError:
        paths = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue  # tolerate corrupt summaries
        if not isinstance(data, dict):
            continue
        results = data.get("results") or []
        out.append({
            "name": path.name,
            "stamp": data.get("stamp") or path.name.split("-", 1)[0],
            "started": data.get("started"),
            "cost_usd": data.get("cost_usd"),
            "models": [r.get("model") for r in results],
            "results": results,
        })
    return jsonify({"ok": True, "cycles": out})


@bp.route("/api/loop/balance")
def api_loop_balance():
    """Per-provider account balance/quota for cost-aware advisement.

    API-read providers (deepseek/kimi/openrouter, glm best-effort) plus
    browser-read consoles (glm coding plan / qwen / minimax) for those
    without a usable API — reads run in a background browser with the
    persistent profile, so entries may arrive one poll later (``pending``).
    ``?login=<provider>`` opens a HEADED window for the one-time Google
    sign-in. Values lag real spend and are stamped ``fetched_at``."""
    from model_harness.core import balance as provider_balance
    from model_harness.core import console_reader

    login = str(request.args.get("login") or "").strip()
    if login:
        return jsonify({"ok": True,
                        "login": console_reader.open_login(login)})

    registry = (getattr(get_harness(), "registry", None) or {})
    keys = provider_balance.providers_with_keys(registry)
    if not keys:
        return jsonify({"ok": True, "providers": {}})
    refresh = request.args.get("refresh") == "1"

    # On-demand refresh of ONE provider (a chip click — e.g. right after a
    # top-up). Blocking on purpose: the click is explicit, so the caller
    # gets the fresh value back, not a pending placeholder. Browser
    # consoles take ~15-30s (launch + SPA settle); API providers ~1s.
    only = str(request.args.get("provider") or "").strip()
    if refresh and only and only in keys:
        if only in console_reader._READERS:
            fresh = console_reader.read_providers([only])
            entry = fresh.get(only) or {
                "ok": False, "source": "browser",
                "error": "browser read returned nothing"}
            return jsonify({"ok": True, "providers": {only: entry}})
        single = provider_balance.fetch_provider_balances(
            {only: keys[only]}, refresh=True)
        return jsonify({"ok": True, "providers": single})

    providers = provider_balance.fetch_provider_balances(
        keys, refresh=refresh)

    # No usable API result but a browser reader? Serve fresh cache, or
    # kick one background read (the client re-polls while pending).
    targets = [p for p, e in providers.items()
               if not e.get("ok") and p in console_reader._READERS]
    if targets:
        cached = console_reader.cached_entries(targets)
        console_reader.refresh_stale(targets, force=refresh)
        for p in targets:
            if cached.get(p):
                providers[p] = cached[p]
            else:
                # No fresh browser value yet — a background read was
                # kicked; the client re-polls while pending.
                providers[p] = {"ok": False, "source": "browser",
                                "pending": True,
                                "endpoint": console_reader._READERS[p]["url"],
                                "error": "browser read in progress"}
    return jsonify({"ok": True, "providers": providers})


@bp.route("/api/job-runs/<execution_id>", methods=["DELETE"])
def api_job_runs_delete(execution_id):
    """Remove one execution's record(s) from job_runs.jsonl (the
    tables only — artifacts on disk are untouched). 404 when absent."""
    from model_harness.workflow import job_runs as jr

    ws = _scheduler()
    data_dir = str(Path(ws.storage_path).parent) if ws is not None else None
    if jr.delete_job_run(execution_id, data_dir):
        return jsonify({"ok": True})
    return jsonify({"ok": False,
                    "error": f"Unknown execution: {execution_id!r}"}), 404


# ── Wiki-update diff history ─────────────────────────────────────────

_HISTORY_DIR = BASE_DIR / "docs" / "wiki" / "history"


@bp.route("/api/wiki/history")
def api_wiki_history():
    out = []
    if _HISTORY_DIR.is_dir():
        for path in sorted(_HISTORY_DIR.glob("*.diff"), reverse=True):
            stat = path.stat()
            out.append({
                "name": path.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime)
                .isoformat(timespec="seconds"),
            })
    return jsonify({"ok": True, "diffs": out[:50]})


@bp.route("/api/wiki/history/<name>")
def api_wiki_history_item(name):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
        return jsonify({"ok": False, "error": "Bad name."}), 400
    path = _HISTORY_DIR / name
    if not path.is_file():
        return jsonify({"ok": False, "error": "Not found."}), 404
    return jsonify({"ok": True, "name": name,
                    "content": path.read_text(encoding="utf-8",
                                              errors="replace")})


# ── Profile-optimize proposal artifacts ──────────────────────────────

_PROPOSALS_DIR = BASE_DIR / "docs" / "plan" / "profile-proposals"


@bp.route("/api/profile-proposals")
def api_profile_proposals():
    """List proposal artifacts (md/patch/eval/error) for the Jobs page.

    Patch files carry a ``status`` (adopted / evaluated / unevaluated)
    and a ``verdict`` with a human-readable ``verdict_reason``:
    ``adopt`` (visible gates pass), ``reject`` (regression), ``pending``
    (no usable evaluation), ``adopted``. The response also carries a
    ``loop`` summary per model: current profile version and a
    recommendation for the next profile-optimize run."""
    adopted = set()
    dismissed = {}
    data_dir = None
    try:
        ws = _scheduler()
        data_dir = Path(ws.storage_path).parent if ws is not None else None
        dismissed = _dismissed_patches(data_dir)
        if data_dir is not None:
            log = data_dir / "profile_adoptions" / "adoptions.jsonl"
            if log.is_file():
                for line in log.read_text(
                        encoding="utf-8").splitlines():
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("patch_file"):
                        adopted.add(rec["patch_file"])
    except Exception:  # status hints are best-effort
        adopted = set()

    out = []
    names = set()
    if _PROPOSALS_DIR.is_dir():
        names = {p.name for p in _PROPOSALS_DIR.iterdir() if p.is_file()}
        for path in sorted(_PROPOSALS_DIR.iterdir(), reverse=True):
            if not (path.is_file() and _proposal_name_ok(path.name)):
                continue
            stat = path.stat()
            entry = {
                "name": path.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime)
                .isoformat(timespec="seconds"),
            }
            if path.name.endswith(".patch.json"):
                stem = path.name[: -len(".patch.json")]
                eval_name = stem + ".eval.json"
                if path.name in dismissed:
                    entry["status"] = "dismissed"
                    entry["verdict"] = "dismissed"
                    entry["verdict_reason"] = (
                        dismissed[path.name] or "in limbo — not pending")
                else:
                    verdict, reason, status = _patch_verdict(
                        path.name, eval_name, names, adopted)
                    entry["status"] = status
                    entry["verdict"] = verdict
                    entry["verdict_reason"] = reason
            out.append(entry)

    return jsonify({"ok": True, "files": out[:100],
                    "loop": _loop_summary(out)})


def _read_eval(eval_name) -> dict | None:
    """Parse a sibling .eval.json; only a real comparison (baseline +
    candidate) counts — error records return None."""
    try:
        ev = json.loads(
            (_PROPOSALS_DIR / eval_name).read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(ev, dict) and "baseline" in ev and "candidate" in ev:
        return ev
    return None


def _patch_verdict(patch_name, eval_name, names, adopted):
    """(verdict, reason, status) for one patch artifact."""
    if patch_name in adopted:
        return "adopted", "already adopted — no action needed", "adopted"
    if eval_name not in names:
        return ("pending",
                "not evaluated yet — run profile-optimize with "
                "auto-evaluate before adopting",
                "unevaluated")
    ev = _read_eval(eval_name)
    if ev is None:
        return ("pending",
                "evaluation incomplete (an error was recorded) — re-run "
                "auto-evaluate",
                "unevaluated")
    deltas = ev.get("deltas") or {}
    base_cps = (ev.get("baseline") or {}).get("cost_per_success")
    pr = deltas.get("pass_rate")
    cps = deltas.get("cost_per_success")
    parts, fail = [], []
    if pr is not None:
        (fail if pr < -0.001 else parts).append(
            f"pass_rate {pr:+.1%}" + (" (regressed)" if pr < -0.001 else ""))
    if cps is not None and base_cps:
        pct = cps / base_cps
        (fail if pct > 0.15 else parts).append(
            f"cost/success {pct:+.0%}" + (" (>15%)" if pct > 0.15 else ""))
    if fail:
        return ("reject",
                "do not adopt: " + ", ".join(fail + parts),
                "evaluated")
    return ("adopt",
            "gates pass — " + (", ".join(parts) if parts
                               else "no regressions detected"),
            "evaluated")


def _loop_summary(files: list[dict]) -> list[dict]:
    """Per-model loop state for the 'when to run next' hint."""
    profiles_dir = BASE_DIR / "config" / "model_profiles"
    models: dict[str, dict] = {}
    if profiles_dir.is_dir():
        for pf in sorted(profiles_dir.glob("*.json")):
            try:
                data = json.loads(pf.read_text(encoding="utf-8"))
            except Exception:
                continue
            model = data.get("model_id") or pf.stem
            models[model] = {"model": model,
                             "profile_version": data.get("version"),
                             "pending": None, "recommendation": ""}
    for f in files:
        name = f.get("name", "")
        if not name.endswith(".patch.json"):
            continue
        model = name.split("-", 1)[1].rsplit(".patch.json", 1)[0] \
            if "-" in name else ""
        entry = models.setdefault(
            model, {"model": model, "profile_version": None,
                    "pending": None, "recommendation": ""})
        # files are newest-first: first patch seen per model is latest
        if entry["pending"] is None and f.get("status") != "adopted":
            entry["pending"] = f.get("verdict")
    for entry in models.values():
        if entry["pending"] == "adopt":
            entry["recommendation"] = (
                "adopt the pending patch, then next iteration after "
                "~1 week of new traces")
        elif entry["pending"] == "reject":
            entry["recommendation"] = (
                "rejected patch on record — next iteration when new "
                "evidence justifies a different delta")
        elif entry["pending"] == "pending":
            entry["recommendation"] = (
                "run profile-optimize with auto-evaluate to evaluate "
                "the pending patch")
        else:
            entry["recommendation"] = (
                "next iteration once new trace evidence accumulates "
                "(~1 week of usage)")
    return sorted(models.values(), key=lambda e: e["model"])


def _proposal_name_ok(name: str) -> bool:
    """Basename-only, .md/.json suffix, no traversal."""
    return (
        re.fullmatch(r"[a-zA-Z0-9_.-]+", name) is not None
        and ".." not in name
        and (name.endswith(".md") or name.endswith(".json"))
    )


@bp.route("/api/profile-proposals/<name>")
def api_profile_proposal_item(name):
    """Read-only fetch of one proposal artifact (validated name)."""
    if not _proposal_name_ok(name):
        return jsonify({"ok": False, "error": "Bad name."}), 400
    path = _PROPOSALS_DIR / name
    if not path.is_file():
        return jsonify({"ok": False, "error": "Not found."}), 404
    return jsonify({"ok": True, "name": name,
                    "content": path.read_text(encoding="utf-8",
                                              errors="replace")})


@bp.route("/api/profile-proposals/<name>/dismiss", methods=["POST"])
def api_profile_proposal_dismiss(name):
    """Move a patch into/out of limbo (profile_adoptions/dismissals.jsonl).

    Limbo keeps the artifacts on disk but takes the patch out of the
    pending queue — for proposals that are stale, superseded, or built
    on invalidated evidence. Body: {"dismissed": true|false,
    "reason": str}. Append-only log; last record per name wins."""
    if not _proposal_name_ok(name) or not name.endswith(".patch.json"):
        return jsonify({"ok": False, "error": "Not found."}), 404
    if not (_PROPOSALS_DIR / name).is_file():
        return jsonify({"ok": False, "error": "Not found."}), 404
    body = request.get_json(silent=True) or {}
    dismissed = bool(body.get("dismissed", True))
    reason = str(body.get("reason") or "").strip()[:500]
    ws = _scheduler()
    data_dir = Path(ws.storage_path).parent if ws is not None else None
    if data_dir is None:
        return jsonify({"ok": False, "error": "no data dir"}), 503
    try:
        log = data_dir / "profile_adoptions" / "dismissals.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "name": name, "dismissed": dismissed, "reason": reason,
            }, ensure_ascii=False) + "\n")
    except OSError as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": True, "name": name, "dismissed": dismissed})


_EVALS_IN_FLIGHT: set = set()
_EVALS_LOCK = threading.Lock()

# Confirmed steps get estimate x this margin, so an accepted run is never
# budget-skipped by a stale default cap (the old flow asked the user to
# type a budget while the real cost was e.g. ~$57 vs a $10 default).
_ESTIMATE_SAFETY = 1.10


@bp.route("/api/profile-proposals/<name>/estimate")
def api_profile_proposal_estimate(name):
    """Pre-flight cost estimate for a patch's human-gated steps.

    Same estimator + suite seeds as ``evaluate_proposal``: the per-pass
    estimate for the subject model on the visible split, multiplied out
    for the two possible steps — evaluate (2 arms x ``reps`` query
    param, default 2) and the adopt held-out gate (1 pass). The
    ``*_budget`` fields add the safety margin; the UI confirms the cost
    with the user and sends that budget back, so a confirmed step never
    budget-skips."""
    import math

    if not name.endswith(".patch.json") or not _proposal_name_ok(name):
        return jsonify({"ok": False,
                        "error": "Not a patch artifact."}), 400
    try:
        reps = min(5, max(1, int(request.args.get("reps", 2))))
    except (TypeError, ValueError):
        reps = 2
    model = name[: -len(".patch.json")].split("-", 1)[1]
    from model_harness.evals import budget
    from model_harness.evals.proposal_eval import (
        HELDOUT_SPLIT,
        SPLIT,
        _seed_from_suite,
        load_suite_split,
    )

    try:
        suite = load_suite_split(_FLASH_OPT_SUITE, SPLIT)
        one = budget.estimate_run(
            model, f"suite:{suite.name}", len(suite.tasks),
            **_seed_from_suite(suite))
        # The adopt gate runs the HELDOUT split — a different task set
        # with its own estimate (it ran ~10% heavier here and ate the
        # old visible-based margin). Mirror run_heldout_check exactly so
        # a confirmed cap never budget-skips the gate.
        heldout_suite = load_suite_split(_FLASH_OPT_SUITE, HELDOUT_SPLIT)
        heldout_one = budget.estimate_run(
            model, f"suite:{heldout_suite.name}",
            len(heldout_suite.tasks), **_seed_from_suite(heldout_suite))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500

    # A model's FIRST held-out gate run measures BOTH arms (pre-patch
    # baseline + candidate) — 2 passes until a baseline is on record.
    first_adoption = False
    try:
        ws = _scheduler()
        if ws is not None:
            from model_harness.evals.proposal_eval import adoptions_dir
            data_dir = str(Path(ws.storage_path).parent)
            first_adoption = not (
                adoptions_dir(data_dir)
                / f"heldout-baseline-{model}.json").is_file()
    except Exception:
        first_adoption = False
    heldout_passes = 2 if first_adoption else 1

    def _total(passes: int) -> dict:
        return {
            "passes": passes,
            "cost_usd": round(one["cost_usd"] * passes, 2),
            "tokens": round(one["tokens"] * passes),
            "seconds": round(one["seconds"] * passes),
        }

    def _budget(cost: float) -> float:
        # round UP to the cent so the margin survives rounding
        return math.ceil(cost * _ESTIMATE_SAFETY * 100) / 100

    # Confidence ladder: the same evaluation at 1..reps repetitions, so
    # the UI can offer "1 rep now, confirm at 2 reps in a later budget
    # window" when the full run is too expensive this window.
    reps_options = [
        {
            "reps": r,
            "passes": 2 * r,
            "cost_usd": round(one["cost_usd"] * 2 * r, 2),
            "tokens": round(one["tokens"] * 2 * r),
            "budget_usd": _budget(one["cost_usd"] * 2 * r),
        }
        for r in range(1, reps + 1)
    ]

    # Budget headroom (same source as GET /api/loop/policy) so the
    # chooser can flag which options fit the current windows.
    headroom: dict = {}
    try:
        ws = _scheduler()
        if ws is not None:
            data_dir = str(Path(ws.storage_path).parent)
            from model_harness.workflow import job_runs as jr
            from model_harness.workflow import loop_policy

            subs = jr.subtotals(jr.load_job_runs(data_dir))
            pol = loop_policy.load_policy(data_dir)
            for key, period in (("daily", "day"), ("weekly", "week"),
                                ("monthly", "month")):
                cap = float(pol.get(f"{key}_budget_usd") or 0)
                spent = subs[period]["cost_usd"]
                headroom[key] = {
                    "cap": cap,
                    "spent": round(spent, 2),
                    "remaining": (round(cap - spent, 2) if cap > 0
                                  else None),
                }
    except Exception:  # headroom is advisory — never fail the estimate
        headroom = {}

    return jsonify({
        "ok": True,
        "model": model,
        "one_pass": one,
        "heldout_one_pass": heldout_one,
        "evaluate": _total(2 * reps),
        "evaluate_budget": _budget(one["cost_usd"] * 2 * reps),
        "heldout": {
            "passes": heldout_passes,
            "cost_usd": round(heldout_one["cost_usd"] * heldout_passes, 2),
            "tokens": round(heldout_one["tokens"] * heldout_passes),
            "seconds": round(heldout_one["seconds"] * heldout_passes),
        },
        "heldout_budget": _budget(heldout_one["cost_usd"] * heldout_passes),
        "first_adoption": first_adoption,
        "reps_options": reps_options,
        "headroom": headroom,
    })


@bp.route("/api/profile-proposals/<name>/evaluate", methods=["POST"])
def api_profile_proposal_evaluate(name):
    """Evaluate an EXISTING patch (visible split, baseline vs candidate)
    in a background thread — the Model-loop "Evaluate patch" action.

    Unlike the auto-evaluate post-step (which evaluates a patch produced
    by the same run), this re-evaluates a patch that already exists,
    e.g. one proposed before auto-evaluate was enabled. Body:
    {"budget_usd": float (default from proposal_eval),
     "repetitions": int (default 1)}. 202 on start, 409 if already
    evaluating this patch, 404 for unknown/invalid names."""
    from model_harness.evals import proposal_eval

    if not _proposal_name_ok(name) or not name.endswith(".patch.json"):
        return jsonify({"ok": False, "error": "Not found."}), 404
    patch_path = _PROPOSALS_DIR / name
    if not patch_path.is_file():
        return jsonify({"ok": False, "error": "Not found."}), 404
    stem = name[: -len(".patch.json")]
    subject = stem.split("-", 1)[1] if "-" in stem else stem

    body = request.get_json(silent=True) or {}
    try:
        budget = float(body.get("budget_usd")) \
            if str(body.get("budget_usd") or "").strip() \
            else proposal_eval.DEFAULT_BUDGET_USD
    except (TypeError, ValueError):
        budget = proposal_eval.DEFAULT_BUDGET_USD
    try:
        reps = max(1, int(body.get("repetitions") or 1))
    except (TypeError, ValueError):
        reps = 1

    with _EVALS_LOCK:
        if name in _EVALS_IN_FLIGHT:
            return jsonify({"ok": False,
                            "error": "already evaluating this patch"}), 409
        _EVALS_IN_FLIGHT.add(name)

    def _run():
        try:
            proposal_eval.evaluate_proposal(
                patch_path, subject, budget_usd=budget, repetitions=reps)
        except Exception:
            logger.warning("patch evaluation failed for %s", name,
                           exc_info=True)
        finally:
            with _EVALS_LOCK:
                _EVALS_IN_FLIGHT.discard(name)

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "name": name, "subject_model_id": subject,
                    "budget_usd": budget, "repetitions": reps}), 202


def _supersede_sibling_patches(adopted_name: str, model: str) -> list:
    """On adoption, limbo every OTHER pending patch of the same model.

    Any other patch for this model was proposed against the profile that
    just changed, so its evaluation is stale by construction — left
    pending, the loop card would ask to "Evaluate patch" on a superseded
    proposal. Appends dismissal records (same format as the dismiss
    route, last record wins); already-adopted/already-dismissed patches
    are untouched. Fail-open — a supersede error never fails the
    adoption. Returns the superseded basenames."""
    try:
        ws = _scheduler()
        if ws is None:
            return []
        data_dir = Path(ws.storage_path).parent
        adopted = _adopted_patches(data_dir)
        dismissed = _dismissed_patches(data_dir)
        siblings = [
            n for n in _patch_names_for_model(model)
            if n != adopted_name and n not in adopted
            and n not in dismissed
        ]
        if not siblings:
            return []
        log = data_dir / "profile_adoptions" / "dismissals.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat(timespec="seconds")
        with log.open("a", encoding="utf-8") as f:
            for n in siblings:
                f.write(json.dumps({
                    "ts": ts, "name": n, "dismissed": True,
                    "reason": f"superseded by adoption of {adopted_name}",
                }, ensure_ascii=False) + "\n")
        return siblings
    except Exception:
        logger.warning("sibling-patch supersede failed", exc_info=True)
        return []


@bp.route("/api/profile-proposals/<name>/adopt", methods=["POST"])
def api_profile_proposal_adopt(name):
    """Human-gated adoption of a proposal patch (Stage C of the
    model-profile optimization loop).

    ``name`` is the ``.patch.json`` artifact; the subject model id is the
    part of the basename after the ``<stamp>-`` prefix. Gates (all 409 on
    failure, nothing written): an auto-eval artifact must exist, the
    visible-split deltas must pass the adoption gates, and the held-out
    split is run once with the candidate behind the request body's
    ``heldout_budget_usd`` cap (default $2.00) against the stored
    held-out baseline. On pass the patch is merged into the live profile
    JSON and an adoption record is appended to
    ``<DATA_DIR>/profile_adoptions/adoptions.jsonl`` — no git commit.

    The held-out eval runs synchronously in this request (the Jobs page
    shows a spinner); moving it to a job is a follow-up if it proves slow.
    """
    from model_harness.evals import proposal_eval

    if not _proposal_name_ok(name) or not name.endswith(".patch.json"):
        return jsonify({"ok": False, "error": "Bad name."}), 400
    patch_path = _PROPOSALS_DIR / name
    if not patch_path.is_file():
        return jsonify({"ok": False, "error": "Not found."}), 404
    stem = name[: -len(".patch.json")]
    subject = stem.split("-", 1)[1] if "-" in stem else stem

    body = request.get_json(silent=True) or {}
    try:
        budget = max(0.0, float(body.get("heldout_budget_usd")))
    except (TypeError, ValueError):
        budget = proposal_eval.DEFAULT_HELDOUT_BUDGET_USD

    try:
        result = proposal_eval.adopt_proposal(
            patch_path, subject, heldout_budget_usd=budget)
    except proposal_eval.AdoptionRejected as e:
        return jsonify(e.payload), 409
    except proposal_eval.ProposalPatchError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    # The profile just changed: every OTHER pending patch for this model
    # was proposed against the old profile — supersede it so the loop
    # card doesn't ask to evaluate a stale sibling.
    superseded = _supersede_sibling_patches(name, subject)
    if superseded:
        result = dict(result)
        result["superseded"] = superseded
    return jsonify(result)
