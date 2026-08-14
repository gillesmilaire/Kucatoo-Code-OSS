# Plan: Self-driving optimization loop ("Autopilot") — minimal-intervention Jobs page

## Problem statement

The Jobs page grew by accretion. Today, running one optimization cycle requires
knowing which model to pick, which form field does what, which artifact to click,
and what order to do it in. State shown can be stale (subject model only updated
after restart). Costs are high because every step is manual and ad-hoc.

Target: the page runs the loop itself. The user sets policy once (budgets, which
models are in scope, how much autonomy) and the page shows state + outcomes.
Human interaction is optional at every step, with a global autonomy level.

## Design principles

- **One cockpit, one flow.** The Model loop table is the whole workflow. Every
  other section becomes detail-on-demand, not a place you must visit to act.
- **Policy over clicks.** Budgets, autonomy level, and model scope are settings,
  set once. Runs are driven by the state machine, not by the user remembering steps.
- **Budget is a hard gate, everywhere.** Every launch (baseline, optimize,
  evaluate, adopt) passes the calibrated estimator and refuses when over cap.
  Loop spend is tracked from job_runs.jsonl and stops the pipeline at three
  nested limits: **daily**, **weekly**, and **monthly** budgets (all three
  enforced; the tightest one binds).
- **Deterministic guidance, LLM only where it thinks.** The state machine picks
  the next step (free, honest); the optimizer model writes proposals (the only
  LLM in the loop).
- **No breaking what's proven.** Existing routes/gates (adopt chain, dismiss,
  eval runner, estimators) stay; autopilot composes them.

## Autonomy levels (global setting, loop_policy.json)

- `manual` — current behavior (buttons, all human-clicked).
- `review_adopt` (default) — autopilot runs baselines/diagnosis/proposals/
  evaluations on its own; adoption (profile goes live) waits for a human click.
- `full` — autopilot also adopts when all gates pass (visible no-regression +
  held-out gate + within budget). Every autonomous adopt is logged and shown
  with an Undo (restore previous profile version) button.

## The autopilot engine

New workflow `profile-loop` (registered like the existing jobs, in
`model_harness/workflow/`): on a schedule (weekly default, per-model staggered)
or manual "Run autopilot now" click, for each in-scope model in priority order:

1. Compute stage from `GET /api/profile-loop/status` logic (reuse
   `_loop_status_cards`, don't duplicate).
2. Act on the stage, each step budget-gated:
   - unprofiled → run baseline (visible split, judge off, model-specific cap)
   - baseline → run profile-optimize (optimizer model from policy, default
     glm-5.2; cheap) — proposals only, no eval
   - proposed+pending → evaluate (reps from policy, default 2 cheap / 1 expensive)
   - proposed+adopt verdict → held-out gate; adopt only in `full` mode
   - proposed+reject → record and wait
   - optimized → wait (recommend re-diagnosis when new trace evidence exists)
3. Stop conditions: any of the three budget windows spent (**daily**,
   **weekly**, or **monthly** loop spend from job_runs.jsonl), the daily run
   count cap, or any step's estimate over its per-step cap → log a line and
   skip to next model.

Policy file `<DATA_DIR>/loop_policy.json` (edited via UI, versioned by mtime):
```json
{
  "autonomy": "review_adopt",
  "daily_budget_usd": 20,
  "weekly_budget_usd": 60,
  "monthly_budget_usd": 100,
  "max_runs_per_day": 6,
  "models": {
    "deepseek-v4-flash": {"enabled": true, "priority": 1, "run_cap_usd": 2},
    "glm-5.2":           {"enabled": true, "priority": 2, "run_cap_usd": 5},
    "qwen3.8-max":       {"enabled": true, "priority": 3, "run_cap_usd": 30},
    "...":               {"enabled": false}
  },
  "optimizer_model": "glm-5.2",
  "eval_repetitions": 2,
  "eval_repetitions_expensive": 1,
  "expensive_over_usd_per_pass": 5
}
```

## UI: the Jobs page becomes the cockpit

Top section **Model loop** (existing table, upgraded):
- Columns: Model · Stage · Profile · Last baseline · Pending · Next step · Auto ☐
- "Auto ☐" per model = enabled in policy (persists via PATCH to a new
  `/api/loop/policy` route, which writes loop_policy.json).
- A single global bar above the table: autonomy dropdown (manual / review_adopt /
  full), daily / weekly / monthly budget inputs with spent readouts (from
  job_runs), and a "Run autopilot now" button (runs the engine once for all
  enabled models).
- The per-card button remains for manual overrides; in autopilot modes it shows
  what the engine *will* do ("scheduled: evaluate, est. $3.10").

Simplification passes (the "everything is one page" part):
- Recent executions keeps its row-click → proposals filter (works, shipped).
- Run exam section stays but is auto-prefilled by cards; no other forms needed.
- **Fix the state-sync bug**: after any PATCH/run, all affected sections refresh
  immediately (the subject-model-stale-until-restart bug). Root cause to verify:
  `runProfileOptimize` PATCHes then POSTs without awaiting fresh schedule state;
  also confirm persisted `initial_vars` survive restart (they should — check
  `Schedule.to_dict`/load path) and that the UI renders from the reloaded state.

## Reporting

After every autopilot cycle, one summary artifact written to
`docs/plan/profile-proposals/<stamp>-autopilot.md` + a dismissible badge on the
Jobs page: per model — what happened, what it cost, what's next. This is the
answer to "what did the loop do while I wasn't looking".

## Implementation phases (each ships green)

- **P0 — state sync + policy plumbing** (small): fix the subject-stale bug;
  `loop_policy.json` load/save + `GET/PATCH /api/loop/policy`; autonomy bar UI
  (no automation yet). Tests: policy round-trip, sync regression test.
- **P1 — autopilot engine** (core): `profile-loop` workflow + scheduler
  registration; stage driver reusing `_loop_status_cards`; budget gates
  (estimator + monthly total from job_runs); summary artifact; "Run autopilot
  now" route + button. Autonomy `review_adopt` and `full` both implemented,
  `full` behind the policy flag. Tests: full engine with fake runners (no real
  LLM/eval calls), budget-stop paths, autonomy gating, adopt-undo.
- **P2 — UI simplification + undo**: adopt Undo (restore previous profile file
  from git or a `.bak`), estimated-cost preview on every card, remove/merge
  redundant controls flagged during P1.
- **P3 (optional, later)**: per-model weekly staggering; trace-evidence
  thresholds ("run optimizer only when ≥N new low-scored traces"); a "history
  of loop cycles" table from the summary artifacts.

## Verification

- Each phase: new offline tests + full suite green (`venv/Scripts/python.exe -m
  pytest tests/ -q`), EXPECTED_RULES + wiki_tables for new routes, node --check
  on jobs.html scripts.
- P1 acceptance: with autonomy=review_adopt and a fake-cheap model, one
  "Run autopilot now" click takes an unprofiled model from nothing to
  proposal-written without further clicks; adoption still requires a human.
- Live smoke (user-driven, cheap): autonomy=review_adopt, flash enabled,
  cap $2 — one click, watch it baseline → propose → evaluate.

## Explicitly out of scope

- No new LLM "guidance" layer (the state machine is the guide; an LLM narrator
  can come later if wanted).
- No changes to the adopt gate math, estimator, or suite definitions.
- No auto-commit to git from the server (adoptions stay human-committed).
