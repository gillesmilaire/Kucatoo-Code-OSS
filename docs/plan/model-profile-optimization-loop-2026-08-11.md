# Model Profile Optimization Loop (human-in-the-middle RSI)

Date: 2026-08-11
Status: spec — not yet implemented
Related: `docs/plan/argus-roadmap-status-2026-08-10.md`, video framing: agent = H(M), optimize H* = argmax_H J(H,M) per model.

## Goal

Close the loop that currently exists only in pieces: scored traces → pattern
diagnosis → proposed harness changes → verified adoption — with a **human
reviewing every proposal** and the harness customized **per model** via data
profiles, never per-model code forks.

First subject: **deepseek-v4-flash** (cheap to evaluate, and it is the
trial/guest default, so improvements benefit every free user). Second: one
contrast model (k3 or deepseek-v4-pro) once the loop is proven.

## Core principle

H stays one codebase. Per-model behavior lives in a **model profile**: a data
overlay resolved at run time, exactly like the BYOK key overlay
(`model_harness/core/user_keys.py` contextvar pattern). Profiles are data, so
the optimizer can propose/evaluate/revert them without touching harness logic.

## 1. Model profiles

New store `model_profiles` (SQLite table in `clients.db`? No — these are
operator-level, not per-customer: use a JSON file per model under
`<DATA_DIR>/model_profiles/<model_id>.json`, versioned in git under
`config/model_profiles/` — git gives us the diff/audit trail for free).

Profile fields (all optional; absent = harness default):

```json
{
  "model_id": "deepseek-v4-flash",
  "version": 7,
  "system_prompt_suffix": "Before claiming a task is complete, list the evidence gathered...",
  "temperature": 0.2,
  "agent": { "max_steps": 40, "recon_step_cap": 5 },
  "mode_addenda": { "explore": "Consult docs/wiki/INDEX.md before source recon." },
  "tool_hints": { "read_pdf": "Always note the page range returned and track coverage." },
  "notes": "v7: added coverage-check rule after trace 20260809_100655 showed skipped pages 1-13"
}
```

Application points (all already exist as seams):

- `ProviderConfig.system_prompt` (config.py) — prepend/append profile text at
  request build; resolved through a `model_harness/core/profiles.py` contextvar
  or direct lookup in `OpenAIAdapter`/agent construction.
- Agent budgets — `create_agent(max_steps=…)` call sites
  (`routes_query.py`, `step_handlers.py:96`).
- Mode addenda — appended after `POLICIES[mode].system_prompt_addendum` in
  `BaseAgent._system_prompt_with_mode()` (agents/base.py:232).
- Generation params — `temperature` etc. on the adapter request.

Cache caveat: same as user-keys — adapters cache clients per model; profile
changes take effect on next run (no cross-user issue here since profiles are
global per model, but document restart/deploy semantics).

## 2. The loop (one iteration)

1. **Baseline J**: run an eval suite (`run_evals.py`, `EVAL_MODEL_ID=<subject>`,
   golden JSON suite) with the current profile. Artifacts: report JSON
   (`evals/report.py`) + scored traces.
2. **Diagnose**: an analysis job aggregates failures — from the eval report
   (`per_expectation` breakdown, `detect_thrash`, efficiency) and from
   production trace scores (`analysis_log.jsonl` — quality/efficiency/process
   means per model). Output: a pattern list ("premature completion claim",
   "recon drift > N steps", "PDF coverage gaps") with example trace refs.
3. **Propose**: a *different, stronger* model (optimizer ≠ optimizee) receives
   the pattern list + current profile and proposes a profile delta. Output is a
   JSON patch to the profile + rationale + the trace evidence it cites.
4. **Evaluate**: rerun the same suite with the candidate profile (A/B, same
   seed tasks). Compare report: pass_rate, per-expectation, trajectory
   efficiency, cost_per_success, judge mean.
5. **Human review**: proposal + both reports + diff surfaced on the Jobs page
   (same review pattern as wiki-update diffs in `docs/wiki/history/`).
   Operator clicks adopt/reject. Adopt → profile version bumps, git commit of
   the JSON file, entry in a `profile_history` log.
6. **Held-out guard**: the suite has a hidden slice (tasks the optimizer never
   sees in diagnosis) evaluated only at adoption time, to catch overfitting to
   the visible tasks.

## 3. Evaluation suite design

- Extend `model_harness/evals/suites/` with `flash_opt_suite.json`: ≥ 50 tasks
  (10 won't distinguish profiles; 50+ starts to). Mix: tool-sequence tasks,
  PDF/document tasks (regression for the known coverage bug), recon-bounded
  explore tasks, plan-mode tasks.
- Split: 70% visible (diagnosis + iteration), 30% held-out (adoption gate).
- Adoption rule (initial, tunable): pass_rate not worse, judge mean up ≥ 0.3,
  cost_per_success not up > 15%, held-out pass_rate not worse.
- **Gap to fill**: eval artifacts are currently saved manually; the loop needs
  the runner to persist structured run records itself
  (`<DATA_DIR>/eval_runs/<stamp>_<model>_<profile_version>.json`).
- **Transfer suite**: `app_build_suite.json` (24 tasks, same ~70/30
  visible/heldout split) checks whether profile gains transfer beyond this
  repo. It runs against small self-contained fixture projects
  (`model_harness/evals/fixtures/projects/`: a Flask app, an argparse CLI, a
  CSV data script, a small stats lib — each with a real seeded bug), seeded
  into the eval workspace by `run_evals.py`. Categories: fix-the-failing-test,
  add-a-small-feature, behavior-preserving refactor, explain-and-document —
  every write task requires verification via `run_tests`/`run_python_script`.
  A profile that only memorizes flash-suite quirks should look no better here;
  gains that hold up on this suite are the ones worth adopting.

## 4. Trace-evidence feed (production side)

Reuse `analysis_log.jsonl`: a small aggregator groups scores by model over a
window, flags patterns below threshold (e.g. process < 6 mean), and appends
them to the diagnosis step's input. This ties the loop to real usage, not
just the synthetic suite — the Argus trace analyses (premature completion,
recon drift) are the first two labeled patterns.

## 5. Budget estimator (experience-updated)

Purpose: before any eval pass or optimization campaign runs, estimate its
token/cost/time budget; update the estimator from observed runs; refuse or
downsize runs that exceed the operator's budget.

Store: `<DATA_DIR>/budget_estimates.json` (or table) — per (model_id,
task_kind) running stats.

Model per (model, task_kind):

```
est_tokens_per_task   = EMA of observed total tokens per task   (α = 0.3)
est_steps_per_task    = EMA of observed steps                   (α = 0.3)
est_cost_per_task     = tokens × ProviderConfig.cost_per_1k_*   (config.py rates)
est_wallclock_per_task= EMA of observed seconds
```

Estimate for a suite run:

```
est_total = n_tasks × est_per_task × safety_factor
safety_factor starts at 1.5, shrinks toward 1.1 as |observations| grows
(min 10 observations before factor < 1.3)
```

Update rule: after every run, write actuals; EMA-update the estimates; record
`estimate vs actual` error so the estimator reports its own calibration
("last 10 runs: estimates averaged 1.2× actual"). Cold start (no history):
seed from suite `max_steps`/`max_tokens` caps × conservative per-step token
heuristic, safety 2.0, marked "uncalibrated".

Surfacing: Jobs page shows the estimate before the operator triggers a run
("est. 1.8M tokens, ~$0.42, ~14 min, calibrated ±20%") and the budget gate
rejects/downsizes when est_cost > remaining budget. This matters most for
Flash: the whole point is that full passes cost cents, so the estimator keeps
campaigns inside a daily token budget.

## 6. Job plumbing (all existing patterns)

- New workflow `profile-optimize` registered like `wiki-update`
  (`workflow/wiki_job.py` pattern): steps = diagnose (AGENT, strong model) →
  propose (AGENT) → evaluate (runs `run_evals.py` twice) → write proposal
  bundle to `docs/plan/profile-proposals/<stamp>-<model>.md` + a diff.
- Model selection per run already works: schedule `model_id` →
  `initial_vars["model_id"]` → `step_handlers.py:96`. Diagnose/propose steps
  default to a strong model; the *subject* under evaluation is a workflow var.
- Review UI: Jobs page, reusing the wiki-history diff viewer pattern.
- Never auto-applies. Adoption is a button that runs the adoption gate checks
  and bumps the profile version.

## 7. Safety rails

- Profiles touch prompts/budgets only — no code, no tool permissions.
- Every profile version in git; one-command rollback = checkout previous
  version.
- Adoption gate: suite pass_rate must not regress; held-out slice must not
  regress; budget estimator must show the next iteration affordable.
- The optimizer model never sees held-out tasks (enforced by suite split
  files, not by prompt promises).
- Reward-hacking watch: judge scores are one input only; adoption requires
  deterministic checks (tool sequences, substrings, step budgets) to hold.

## 8. Rollout stages

1. **Stage A** (no optimizer): model profiles + application seams + eval
   runner persistence + budget estimator with EMA updates. Operator edits
   profiles by hand; estimator learns. Small, fully testable offline.
2. **Stage B**: diagnosis job (pattern aggregation from eval reports +
   `analysis_log.jsonl`), proposals written by a strong model, human applies
   manually. Suite ≥ 50 tasks with held-out split.
   Optional auto-evaluation: when the `auto_evaluate` workflow var is set
   (schedule `initial_vars`, or `PROFILE_OPTIMIZE_AUTO_EVALUATE=1` as the
   operator default), a post-run hook (`evals/proposal_eval.py`,
   `profile_job.maybe_evaluate_proposal`) applies the proposal patch to a
   temp copy of the profiles dir, runs the visible split twice (current vs
   candidate) behind a budget cap (`eval_budget_usd`, default $1.00), and
   writes `<stamp>-<model>.eval.json` plus a comparison table appended to
   the proposal `.md`. Adoption stays manual; eval failures never fail the
   workflow run.
3. **Stage C** (shipped 2026-08-12): human-gated adoption from the Jobs page.
   `POST /api/profile-proposals/<name>/adopt` (`web/routes_scheduler.py`,
   logic in `evals/proposal_eval.adopt_proposal`) requires the auto-eval
   artifact, re-checks the visible-split gates (pass_rate no regress
   beyond 0.001, cost_per_success rise ≤ 15%), then runs the held-out
   split once behind a budget cap (`heldout_budget_usd`, default $2.00)
   against the stored held-out baseline in
   `<DATA_DIR>/profile_adoptions/` (first run records the baseline). On
   pass the patch is merged into `config/model_profiles/<model>.json` and
   an adoption record appended to `adoptions.jsonl`; no git commit. The
   Jobs page patch viewer shows an "Adopt profile" button + budget input.
   Budget-gated campaigns and a second model onboarded remain open.

## 9. Testing

- Profile application: unit tests per seam (prompt composition, budget
  override, mode addendum).
- Estimator: synthetic observation streams → EMA convergence, safety-factor
  decay, calibration report correctness, cold-start behavior.
- Loop: fake judge/adapter (existing evals fakes) end-to-end iteration with a
  toy suite; adoption gate accept/reject paths.
- New routes (review/adopt) → `EXPECTED_RULES` + `scripts/wiki_tables.py`.
