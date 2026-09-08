"""Optional auto-evaluation of profile-optimize proposals — Stage B of the
model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md).

When the workflow toggle is on (see ``workflow/profile_job.py`` — schedule
``initial_vars.auto_evaluate`` or the ``PROFILE_OPTIMIZE_AUTO_EVALUATE``
env var), the post-run hook evaluates the agent's proposed profile patch
by running the visible split of the flash-opt suite twice: once against
the current profile (baseline) and once against the patched candidate,
then writes a comparison artifact next to the proposal bundle
(``<stamp>-<model>.eval.json``) and appends a markdown comparison table
to the proposal ``.md``. Adoption stays manual — this only informs the
human reviewer.

Patch shape (written by the optimizer agent per
``docs/plan/profile-optimize-prompt.md``):

- a bare JSON object of profile fields (field-level merge onto the
  current profile), or
- ``{"op": "replace_profile", "profile": {...}}`` (full replacement).

Only known profile schema fields are accepted and strictly type-checked;
anything else fails closed (``ProposalPatchError``).

Isolation: the patch is applied to a temp COPY of the profiles dir; the
live ``config/model_profiles/`` is never touched. Each suite run is a
``run_evals.py`` subprocess pointed at the right profiles dir via the
``MODEL_PROFILES_DIR`` env var (``EVAL_MODEL_ID`` selects the subject).

Budget gate: before running, ``budget.estimate_run`` estimates the cost
of ONE visible-split pass; if two passes would exceed the cap (workflow
var ``eval_budget_usd``, default $1.00) the evaluation is skipped and
the artifact records ``{"skipped": "budget", "estimate": ...}``.

Stage C (same spec, §8): ``adopt_proposal()`` is the human-gated
adoption path behind ``POST /api/profile-proposals/<name>/adopt``. It
re-checks the visible-split gates from the eval artifact, runs the
held-out split once with the candidate behind a budget cap
(``run_heldout_check()``), and only then merges the patch into the live
``config/model_profiles/<model>.json`` and appends an adoption record to
``<DATA_DIR>/profile_adoptions/adoptions.jsonl``. It never git-commits.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from model_harness.evals.dataset import SUITES_DIR, load_suite_split

logger = logging.getLogger(__name__)

DEFAULT_SUITE_PATH = SUITES_DIR / "flash_opt_suite.json"
DEFAULT_BUDGET_USD = 1.00
SPLIT = "visible"

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Known profile schema fields (model_harness/core/profiles.py) and their
# expected types. Strict on purpose: the proposal eval is the last
# machine gate before a human reads the patch.
_FIELD_TYPES = {
    "model_id": str,
    "version": int,
    "system_prompt_suffix": str,
    "temperature": (int, float),
    "agent": dict,
    "mode_addenda": dict,
    "tool_hints": dict,
    "notes": str,
}


class ProposalPatchError(ValueError):
    """Raised when a proposal patch JSON is missing or fails validation."""


def _check_fields(fields: dict, subject_model_id: str) -> None:
    """Strictly type-check a patch/profile body (fail closed)."""
    for key, value in fields.items():
        expected = _FIELD_TYPES.get(key)
        if expected is None:
            raise ProposalPatchError(f"unknown profile field {key!r}")
        if isinstance(value, bool) or not isinstance(value, expected):
            raise ProposalPatchError(
                f"field {key!r}: expected {expected}, got {type(value)}")
    if "model_id" in fields and fields["model_id"] != subject_model_id:
        raise ProposalPatchError(
            f"patch model_id {fields['model_id']!r} does not match subject "
            f"{subject_model_id!r}")
    agent = fields.get("agent")
    if agent is not None:
        extra = set(agent) - {"max_steps"}
        steps = agent.get("max_steps")
        if extra or not isinstance(steps, int) or isinstance(steps, bool) \
                or steps <= 0:
            raise ProposalPatchError(
                "'agent' may only set 'max_steps' (positive int)")
    for name in ("mode_addenda", "tool_hints"):
        table = fields.get(name)
        if table is not None and not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in table.items()):
            raise ProposalPatchError(f"{name!r} must map strings to strings")


def validate_patch(patch_path, subject_model_id: str) -> tuple[str, dict]:
    """Load and validate a proposal patch.

    Returns ``(mode, fields)`` where mode is ``"merge"`` (bare field
    object) or ``"replace"`` (``replace_profile`` op). Raises
    ``ProposalPatchError`` on anything else.
    """
    path = Path(patch_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ProposalPatchError(f"patch file unreadable: {e}") from e
    except json.JSONDecodeError as e:
        raise ProposalPatchError(f"patch file is not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise ProposalPatchError("patch must be a JSON object")

    if "op" in raw:
        if raw.get("op") != "replace_profile" or set(raw) != {"op", "profile"} \
                or not isinstance(raw.get("profile"), dict):
            raise ProposalPatchError(
                "unsupported op shape — expected "
                '{"op": "replace_profile", "profile": {...}}')
        mode, fields = "replace", raw["profile"]
    else:
        if not raw:
            raise ProposalPatchError("patch is empty")
        mode, fields = "merge", raw
    _check_fields(fields, subject_model_id)
    return mode, fields


def apply_patch(src_dir: Path, dst_dir: Path, subject_model_id: str,
                mode: str, fields: dict) -> Path:
    """Copy ``src_dir`` to ``dst_dir`` and apply the patch there.

    Shared by the candidate evaluation and the Stage C adoption path so
    both use identical merge semantics (field-level merge; ``agent`` /
    ``mode_addenda`` / ``tool_hints`` deep-merged; ``replace`` op writes
    the profile wholesale).
    """
    if src_dir.is_dir():
        shutil.copytree(src_dir, dst_dir)
    else:
        dst_dir.mkdir(parents=True)
    target = dst_dir / f"{subject_model_id}.json"
    if mode == "replace":
        new_profile = dict(fields)
    else:
        current = {}
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            current = loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            pass
        new_profile = {**current, **fields}
        for key in ("agent", "mode_addenda", "tool_hints"):
            # Deep-merge nested tables so a delta does not clobber the
            # sibling keys of the current profile.
            if isinstance(current.get(key), dict) and \
                    isinstance(fields.get(key), dict):
                new_profile[key] = {**current[key], **fields[key]}
    new_profile.setdefault("model_id", subject_model_id)
    target.write_text(
        json.dumps(new_profile, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return target


def _seed_from_suite(suite) -> dict:
    """Cold-start budget seeds from suite caps (same rule as run_evals)."""
    token_caps = [t.max_tokens for t in suite.tasks if t.max_tokens]
    step_caps = [t.max_steps for t in suite.tasks if t.max_steps]
    seeds: dict = {}
    if token_caps:
        seeds["seed_tokens_per_task"] = sum(token_caps) / len(token_caps)
    if step_caps:
        seeds.setdefault(
            "seed_tokens_per_task", sum(step_caps) / len(step_caps) * 2000)
        seeds["seed_seconds_per_task"] = sum(step_caps) / len(step_caps) * 10
    return seeds


def _headline_metrics(report: dict) -> dict:
    """The headline numbers a reviewer compares between runs."""
    return {
        "pass_rate": report.get("pass_rate"),
        "judge_mean": (report.get("judge") or {}).get("mean_score"),
        "cost_per_success": (report.get("cost_per_success") or {})
        .get("tokens_per_pass"),
        "total_tokens": (report.get("totals") or {}).get("tokens"),
        "mean_efficiency": (report.get("trajectory") or {})
        .get("mean_efficiency"),
    }


def _mean_metrics(reports: list[dict]) -> dict:
    """Mean headline metrics across repeated runs of the same arm."""
    metrics = [_headline_metrics(r) for r in reports]
    out = {}
    for key in metrics[0]:
        vals = [m[key] for m in metrics
                if isinstance(m.get(key), (int, float))]
        out[key] = round(sum(vals) / len(vals), 6) if vals else None
    return out


def _deltas(baseline: dict, candidate: dict) -> dict:
    out = {}
    for key in baseline:
        b, c = baseline[key], candidate.get(key)
        out[key] = (round(c - b, 4)
                    if isinstance(b, (int, float))
                    and isinstance(c, (int, float)) else None)
    return out


def run_suite_subprocess(suite_path, subject_model_id: str,
                         profiles_dir, split: str = SPLIT) -> dict:
    """Run one eval pass as a run_evals.py subprocess.

    ``MODEL_PROFILES_DIR`` selects the profiles overlay (live dir for the
    baseline, temp patched dir for the candidate); ``EVAL_MODEL_ID`` the
    subject model; ``split`` the suite slice (``visible`` for proposal
    evaluation, ``heldout`` for the adoption gate). Returns the parsed
    suite report. Exit code 1 (task failures) still carries a valid
    report; exit code 2 is a run error.
    """
    env = dict(os.environ)
    env["EVAL_MODEL_ID"] = subject_model_id
    env["MODEL_PROFILES_DIR"] = str(profiles_dir)
    # --no-judge: the loop's baseline/candidate comparison stays on the
    # deterministic checks only (run_evals real runs default the rubric
    # judge ON; here it would add cost and noise to the adoption gate).
    proc = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "run_evals.py"),
         "--suite", str(suite_path), "--split", split, "--output", "json",
         "--no-judge"],
        capture_output=True, text=True, env=env, timeout=3600)
    if proc.returncode == 2:
        raise RuntimeError(
            f"eval run failed: {proc.stderr.strip()[:300]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"eval run produced no report JSON: {e}") from e


def evaluate_proposal(
    patch_path,
    subject_model_id: str,
    *,
    profiles_dir=None,
    suite_path=None,
    budget_usd: float = DEFAULT_BUDGET_USD,
    repetitions: int = 1,
    run_suite_fn=None,
) -> dict:
    """Evaluate a proposal patch against the current profile.

    Writes ``<patch base>.eval.json`` next to the patch and returns the
    comparison dict. ``run_suite_fn(suite_path, subject, profiles_dir)``
    is injectable for tests; the default is :func:`run_suite_subprocess`.

    ``repetitions`` runs each arm N times and aggregates means —
    single-run pass_rate swings of ±5 tasks are common, so the loop
    uses 2-3 repetitions when it needs to resolve small deltas.
    """
    from model_harness.core import profiles
    from model_harness.evals import budget

    patch_path = Path(patch_path)
    mode, fields = validate_patch(patch_path, subject_model_id)
    current_dir = Path(profiles_dir) if profiles_dir else profiles.profiles_dir()
    suite_path = Path(suite_path) if suite_path else DEFAULT_SUITE_PATH
    run_suite = run_suite_fn or run_suite_subprocess
    repetitions = max(1, int(repetitions))
    eval_path = patch_path.with_name(
        patch_path.name.replace(".patch.json", ".eval.json"))

    suite = load_suite_split(suite_path, SPLIT)
    task_kind = f"suite:{suite.name}"
    estimate = budget.estimate_run(
        subject_model_id, task_kind, len(suite.tasks),
        **_seed_from_suite(suite))
    calibration = budget.calibration_report(subject_model_id)

    comparison: dict = {
        "subject_model_id": subject_model_id,
        "patch": patch_path.name,
        "patch_mode": mode,
        "suite": str(suite_path),
        "split": SPLIT,
        "n_tasks": len(suite.tasks),
        "repetitions": repetitions,
        "budget": {
            "cap_usd": budget_usd,
            "estimate_one_pass": estimate,
            "calibration_mean_ratio": calibration["mean_ratio"],
        },
    }

    if estimate["cost_usd"] * 2 * repetitions > budget_usd:
        comparison["skipped"] = "budget"
        comparison["estimate"] = estimate
        logger.info(
            "proposal eval skipped: est. $%.2f x%d passes exceeds cap $%.2f",
            estimate["cost_usd"], 2 * repetitions, budget_usd)
        eval_path.write_text(
            json.dumps(comparison, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        return comparison

    baseline_reports, candidate_reports = [], []
    with tempfile.TemporaryDirectory(prefix="profile-candidate-") as tmp:
        candidate_dir = Path(tmp) / "profiles"
        apply_patch(current_dir, candidate_dir, subject_model_id,
                    mode, fields)
        for _ in range(repetitions):
            baseline_reports.append(
                run_suite(suite_path, subject_model_id, current_dir))
        for _ in range(repetitions):
            candidate_reports.append(
                run_suite(suite_path, subject_model_id, candidate_dir))

    baseline = _mean_metrics(baseline_reports)
    candidate = _mean_metrics(candidate_reports)
    comparison.update({
        "baseline": baseline,
        "candidate": candidate,
        "deltas": _deltas(baseline, candidate),
        "rep_pass_rates": {
            "baseline": [r.get("pass_rate") for r in baseline_reports],
            "candidate": [r.get("pass_rate") for r in candidate_reports],
        },
    })
    eval_path.write_text(
        json.dumps(comparison, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    logger.info("proposal eval written: %s", eval_path)
    return comparison


def append_comparison_md(md_path, comparison: dict) -> None:
    """Append a short baseline-vs-candidate table to the proposal .md."""
    path = Path(md_path)
    if not path.is_file() or "baseline" not in comparison:
        return
    base, cand, deltas = (
        comparison["baseline"], comparison["candidate"], comparison["deltas"])

    def _fmt(v):
        return "n/a" if v is None else (
            f"{v:.4g}" if isinstance(v, float) else str(v))

    rows = [
        "",
        "## Auto-evaluation (visible split, proposal candidate vs current)",
        "",
        "| metric | current | candidate | delta |",
        "|---|---|---|---|",
    ]
    for key in ("pass_rate", "judge_mean", "cost_per_success",
                "mean_efficiency", "total_tokens"):
        d = deltas.get(key)
        rows.append(
            f"| {key} | {_fmt(base.get(key))} | {_fmt(cand.get(key))} "
            f"| {_fmt(round(d, 4)) if isinstance(d, (int, float)) else 'n/a'} |")
    cal = (comparison.get("budget") or {}).get("calibration_mean_ratio")
    rows += [
        "",
        f"Budget estimate calibration (mean est/actual ratio): "
        f"{'uncalibrated (cold start)' if cal is None else f'{cal:.2f}'}. "
        "Adopt via the Jobs page artifact viewer (Stage C gate); see the "
        "eval JSON next to this file.",
        "",
    ]
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join(rows))


# ── Stage C: human-gated adoption ────────────────────────────────

HELDOUT_SPLIT = "heldout"
DEFAULT_HELDOUT_BUDGET_USD = 2.00
# Adoption-gate tolerances (spec §3 "Adoption rule"): pass rates may
# wobble by a rounding epsilon; cost_per_success may rise at most 15%.
PASS_RATE_TOLERANCE = 0.001
COST_RISE_TOLERANCE = 0.15


class AdoptionRejected(Exception):
    """An adoption gate failed; ``payload`` is the 409 response body."""

    def __init__(self, payload: dict):
        super().__init__(str(payload.get("error")))
        self.payload = payload


def adoptions_dir(data_dir=None) -> Path:
    """``<DATA_DIR>/profile_adoptions`` — adoption log + held-out baselines.

    Resolution mirrors evals/budget.py (``DATA_DIR`` / ``HARNESS_DATA_DIR``
    env vars), defaulting to the repo's ``data/`` dir.
    """
    base = data_dir or os.environ.get("DATA_DIR") \
        or os.environ.get("HARNESS_DATA_DIR")
    root = Path(base) if base else _REPO_ROOT / "data"
    return root / "profile_adoptions"


def check_visible_gates(comparison: dict) -> list[str]:
    """Visible-split adoption gates from an eval.json comparison.

    Returns the list of failure reasons (empty = pass). Rules:
    ``pass_rate`` must not regress beyond ``PASS_RATE_TOLERANCE``;
    ``cost_per_success`` must not rise by more than
    ``COST_RISE_TOLERANCE`` — skipped when either side is null/0, since
    no meaningful ratio exists (e.g. zero passes on one side);
    ``judge_mean`` carries no gate and is skipped when null (suites
    without a judge leave it null).
    """
    baseline = comparison.get("baseline")
    candidate = comparison.get("candidate")
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        return ["eval artifact has no baseline/candidate comparison "
                "(evaluation was skipped or failed)"]
    failures = []
    b, c = baseline.get("pass_rate"), candidate.get("pass_rate")
    if isinstance(b, (int, float)) and isinstance(c, (int, float)):
        if c < b - PASS_RATE_TOLERANCE:
            failures.append(f"pass_rate regressed: {b:.4g} -> {c:.4g}")
    b, c = baseline.get("cost_per_success"), candidate.get("cost_per_success")
    if isinstance(b, (int, float)) and b and isinstance(c, (int, float)):
        rise = (c - b) / b
        if rise > COST_RISE_TOLERANCE:
            failures.append(
                f"cost_per_success rose {rise:.1%}: {b:.4g} -> {c:.4g}")
    return failures


def run_heldout_check(
    patch_path,
    subject_model_id: str,
    *,
    profiles_dir=None,
    suite_path=None,
    budget_usd: float = DEFAULT_HELDOUT_BUDGET_USD,
    data_dir=None,
    run_suite_fn=None,
) -> dict:
    """Run the held-out split once with the candidate profile applied.

    Same machinery as :func:`evaluate_proposal` — the patch is applied to
    a temp copy of the profiles dir and one ``run_evals.py`` pass runs on
    the held-out split — budget-gated by ``budget_usd`` (cap on ONE
    pass). ``run_suite_fn(suite_path, subject, profiles_dir, split=...)``
    is injectable for tests.

    The result is compared against the stored held-out baseline
    (``adoptions_dir()/heldout-baseline-<model>.json``). A model's FIRST
    held-out gate run measures BOTH arms — the current (pre-patch)
    profile and the candidate — stores the PRE-PATCH arm as the
    baseline, and compares the candidate against it (``status`` is still
    ``"baseline_recorded"``, but it is now a real comparison, not the
    candidate grading its own homework; regression rejects as usual).
    Later runs cost one pass: the candidate's held-out pass_rate must be
    >= baseline - ``PASS_RATE_TOLERANCE``. A missing pass_rate on either
    side cannot regress, so it passes.

    The budget cap covers the WHOLE check: one estimated pass normally,
    two on the first run (both arms).

    Returns a status dict: ``budget_skipped`` (with ``estimate``),
    ``baseline_recorded`` (first run, compared, passed), ``passed``, or
    ``regressed`` (with both pass rates).
    """
    from model_harness.core import profiles
    from model_harness.evals import budget

    patch_path = Path(patch_path)
    mode, fields = validate_patch(patch_path, subject_model_id)
    current_dir = Path(profiles_dir) if profiles_dir else profiles.profiles_dir()
    suite_path = Path(suite_path) if suite_path else DEFAULT_SUITE_PATH
    run_suite = run_suite_fn or run_suite_subprocess

    suite = load_suite_split(suite_path, HELDOUT_SPLIT)
    estimate = budget.estimate_run(
        subject_model_id, f"suite:{suite.name}", len(suite.tasks),
        **_seed_from_suite(suite))

    adir = adoptions_dir(data_dir)
    baseline_path = adir / f"heldout-baseline-{subject_model_id}.json"
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        baseline = None
    first_run = not isinstance(baseline, dict)

    passes_needed = 2 if first_run else 1
    if estimate["cost_usd"] * passes_needed > budget_usd:
        logger.info(
            "held-out check skipped: est. $%.2f x%d passes exceeds cap "
            "$%.2f", estimate["cost_usd"], passes_needed, budget_usd)
        return {"status": "budget_skipped", "estimate": estimate,
                "passes_needed": passes_needed}

    with tempfile.TemporaryDirectory(prefix="profile-heldout-") as tmp:
        candidate_dir = Path(tmp) / "profiles"
        apply_patch(current_dir, candidate_dir, subject_model_id,
                    mode, fields)
        candidate = _headline_metrics(
            run_suite(suite_path, subject_model_id, candidate_dir,
                      split=HELDOUT_SPLIT))
        if first_run:
            # Measure the CURRENT (pre-patch) profile on the same split —
            # the recorded bar must be a real observation of what we are
            # about to replace, not the candidate's own result.
            baseline = _headline_metrics(
                run_suite(suite_path, subject_model_id, current_dir,
                          split=HELDOUT_SPLIT))

    if first_run:
        record = dict(baseline)
        record.update({
            "model_id": subject_model_id,
            "recorded_from": patch_path.name,
            "baseline_of": "pre-patch profile (measured at first gate "
                           "run, not the candidate)",
            "suite": str(suite_path),
        })
        adir.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        logger.info("held-out baseline measured (pre-patch arm): %s",
                    baseline_path)

    b, c = baseline.get("pass_rate"), candidate.get("pass_rate")
    out = {"candidate": candidate, "baseline": baseline,
           "baseline_pass_rate": b, "candidate_pass_rate": c}
    if isinstance(b, (int, float)) and isinstance(c, (int, float)) \
            and c < b - PASS_RATE_TOLERANCE:
        out["status"] = "regressed"
    else:
        out["status"] = "baseline_recorded" if first_run else "passed"
    return out


def adopt_proposal(
    patch_path,
    subject_model_id: str,
    *,
    profiles_dir=None,
    suite_path=None,
    heldout_budget_usd: float = DEFAULT_HELDOUT_BUDGET_USD,
    data_dir=None,
    run_suite_fn=None,
) -> dict:
    """Adopt a proposal patch into the live profile (Stage C).

    Gates, in order — every failure raises :class:`AdoptionRejected`
    carrying the 409 response payload, and nothing is written:

    1. an auto-evaluation artifact (``<patch base>.eval.json``) must
       exist — adoption must be evidence-based;
    2. the visible-split gates from that eval (:func:`check_visible_gates`);
    3. the held-out gate (:func:`run_heldout_check`) behind the
       ``heldout_budget_usd`` cap.

    On pass the patch is merged into the live
    ``config/model_profiles/<model>.json`` with the exact merge semantics
    of the candidate evaluation (:func:`apply_patch`), and an adoption
    record is appended to ``adoptions_dir()/adoptions.jsonl``. NO git
    commit — the operator reviews and commits the profile diff by hand.
    """
    from model_harness.core import profiles

    patch_path = Path(patch_path)
    mode, fields = validate_patch(patch_path, subject_model_id)
    current_dir = Path(profiles_dir) if profiles_dir else profiles.profiles_dir()

    eval_path = patch_path.with_name(
        patch_path.name.replace(".patch.json", ".eval.json"))
    try:
        comparison = json.loads(eval_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        comparison = None
    if not isinstance(comparison, dict):
        raise AdoptionRejected(
            {"ok": False, "error": "no evaluation; run auto-evaluate first"})

    failures = check_visible_gates(comparison)
    if failures:
        raise AdoptionRejected({
            "ok": False,
            "error": "visible-split gate failed",
            "failures": failures,
            "deltas": comparison.get("deltas"),
        })

    heldout = run_heldout_check(
        patch_path, subject_model_id, profiles_dir=current_dir,
        suite_path=suite_path, budget_usd=heldout_budget_usd,
        data_dir=data_dir, run_suite_fn=run_suite_fn)
    if heldout["status"] == "budget_skipped":
        raise AdoptionRejected({
            "ok": False,
            "error": "heldout_skipped_budget",
            "estimate": heldout["estimate"],
        })
    if heldout["status"] == "regressed":
        raise AdoptionRejected({
            "ok": False,
            "error": "held-out gate failed",
            "heldout": heldout,
        })

    target = current_dir / f"{subject_model_id}.json"
    from_version = None
    try:
        current = json.loads(target.read_text(encoding="utf-8"))
        version = current.get("version") if isinstance(current, dict) else None
        from_version = version if isinstance(version, int) else None
    except (OSError, json.JSONDecodeError):
        pass

    # Merge on a temp copy (apply_patch never writes into src_dir), then
    # replace the live profile file with the merged result.
    with tempfile.TemporaryDirectory(prefix="profile-adopt-") as tmp:
        merged = apply_patch(current_dir, Path(tmp) / "profiles",
                             subject_model_id, mode, fields)
        new_profile = json.loads(merged.read_text(encoding="utf-8"))
    current_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(new_profile, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    version = new_profile.get("version")
    to_version = version if isinstance(version, int) else None

    record = {
        "ts": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "model": subject_model_id,
        "patch_file": patch_path.name,
        "from_version": from_version,
        "to_version": to_version,
        "eval_deltas": comparison.get("deltas"),
        "heldout": heldout,
    }
    adir = adoptions_dir(data_dir)
    adir.mkdir(parents=True, exist_ok=True)
    with (adir / "adoptions.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    logger.info(
        "profile adopted: %s v%s -> v%s (%s)",
        subject_model_id, from_version, to_version, patch_path.name)
    return {
        "ok": True,
        "profile_version": to_version,
        "heldout": heldout["status"],
        "eval_deltas": comparison.get("deltas"),
    }
