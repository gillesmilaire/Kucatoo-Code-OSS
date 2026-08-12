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
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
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


def _apply_patch(src_dir: Path, dst_dir: Path, subject_model_id: str,
                 mode: str, fields: dict) -> Path:
    """Copy ``src_dir`` to ``dst_dir`` and apply the patch there."""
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


def _deltas(baseline: dict, candidate: dict) -> dict:
    out = {}
    for key in baseline:
        b, c = baseline[key], candidate.get(key)
        out[key] = (round(c - b, 4)
                    if isinstance(b, (int, float))
                    and isinstance(c, (int, float)) else None)
    return out


def run_suite_subprocess(suite_path, subject_model_id: str,
                         profiles_dir) -> dict:
    """Run one visible-split eval pass as a run_evals.py subprocess.

    ``MODEL_PROFILES_DIR`` selects the profiles overlay (live dir for the
    baseline, temp patched dir for the candidate); ``EVAL_MODEL_ID`` the
    subject model. Returns the parsed suite report. Exit code 1 (task
    failures) still carries a valid report; exit code 2 is a run error.
    """
    env = dict(os.environ)
    env["EVAL_MODEL_ID"] = subject_model_id
    env["MODEL_PROFILES_DIR"] = str(profiles_dir)
    proc = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "run_evals.py"),
         "--suite", str(suite_path), "--split", SPLIT, "--output", "json"],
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
    run_suite_fn=None,
) -> dict:
    """Evaluate a proposal patch against the current profile.

    Writes ``<patch base>.eval.json`` next to the patch and returns the
    comparison dict. ``run_suite_fn(suite_path, subject, profiles_dir)``
    is injectable for tests; the default is :func:`run_suite_subprocess`.
    """
    from model_harness.core import profiles
    from model_harness.evals import budget

    patch_path = Path(patch_path)
    mode, fields = validate_patch(patch_path, subject_model_id)
    current_dir = Path(profiles_dir) if profiles_dir else profiles.profiles_dir()
    suite_path = Path(suite_path) if suite_path else DEFAULT_SUITE_PATH
    run_suite = run_suite_fn or run_suite_subprocess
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
        "budget": {
            "cap_usd": budget_usd,
            "estimate_one_pass": estimate,
            "calibration_mean_ratio": calibration["mean_ratio"],
        },
    }

    if estimate["cost_usd"] * 2 > budget_usd:
        comparison["skipped"] = "budget"
        comparison["estimate"] = estimate
        logger.info(
            "proposal eval skipped: est. $%.2f x2 passes exceeds cap $%.2f",
            estimate["cost_usd"], budget_usd)
        eval_path.write_text(
            json.dumps(comparison, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        return comparison

    with tempfile.TemporaryDirectory(prefix="profile-candidate-") as tmp:
        candidate_dir = Path(tmp) / "profiles"
        _apply_patch(current_dir, candidate_dir, subject_model_id,
                     mode, fields)
        baseline_report = run_suite(suite_path, subject_model_id, current_dir)
        candidate_report = run_suite(
            suite_path, subject_model_id, candidate_dir)

    baseline = _headline_metrics(baseline_report)
    candidate = _headline_metrics(candidate_report)
    comparison.update({
        "baseline": baseline,
        "candidate": candidate,
        "deltas": _deltas(baseline, candidate),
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
        "Adoption remains manual; see the eval JSON next to this file.",
        "",
    ]
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join(rows))
