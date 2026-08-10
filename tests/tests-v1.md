# Live Tests — Argus Improvements (v1)

**SUPERSEDED by `tests/tests-v2.md`** (2026-08-10) — kept for history.

**Version:** v1 — 2026-08-10
**Purpose:** manual, token-frugal live tests that let you *observe* each Argus
improvement working in the running app. Automated correctness coverage lives in
the pytest suite (`tests/test_mission_deadends.py`, `test_admission_gate.py`,
`test_verification_guard.py`, `test_review_pass.py`, `test_blocked_state.py`) —
this doc is for understanding and eyeballing behavior, not for CI.

**Frugality rules:**
- Default model for every test: **deepseek-v4-flash**.
- Each prompt is deliberately tiny. Estimated cost per test: well under 1 cent.
- Zero-token checks (curl, file inspection) are used wherever the mechanism is
  observable without a model call — do those first.
- A **full-pass matrix** (all 10 models) is at the bottom; run it only
  occasionally, e.g. after changing routing config.

**Where things live:**
- Traces: `D:\kucatoo-code\harness-data\traces\*.json` (newest = last run).
  The trace contains `state.context` — look for `mission`, `review`,
  `dead_ends_cited`, `dead_end_recorded`, `stop_reason`.
- Dead-end log: `<workspace>\.kucatoo_deadends.jsonl`.
- Candidates API: `curl http://127.0.0.1:5000/api/memory/candidates`

**Gotcha that will confuse you otherwise — the self-workspace clamp:** when the
active workspace is Kucatoo-Code's own source tree, every agent run is clamped
to **explore** (read-only) no matter what mode you pick, so an agent can never
modify the running app (`routes_query.py`, `self_workspace_active()`). Tests
that need write modes (T4) must run against a **different workspace** — switch
in the Workspaces tab first (e.g. one of the Kucatoo-Sites projects).

---

## T0 — Smoke (30 seconds, ~10 tokens)

- **UI:** Direct mode, model `deepseek-v4-flash`.
- **Prompt:** `Reply with exactly: OK`
- **Pass:** response `OK`; a `done` event with cost/tokens shown.
- **Why:** confirms the model/key path before testing anything else.

## T1 — Mission contract (1 small agent run)

- **UI:** Agent ON, mode **explore**, model `deepseek-v4-flash`.
- **Prompt:** `List the top-level entries of the workspace root, then stop.`
- **Pass:**
  1. Run completes with a file listing.
  2. Open the newest trace JSON → `state.mission` exists with
     `objective` = the goal and `verification_criteria` mentioning
     file:line evidence (explore mode).
- **What you're seeing:** every run now carries an explicit contract
  (intent / objective / constraints / verification criteria) injected into the
  system prompt and persisted in the trace — the thing "done" is checked against.

## T2 — BLOCKED terminal state + dead-end recording (1 small agent run)

- **UI:** Agent ON, mode **explore**, model `deepseek-v4-flash`.
- **Prompt:** `Verify that the function parse() in Z:\definitely\missing\file.py works correctly.`
- **Pass:**
  1. The agent cannot read the file, so it cannot verify — it should end with
     `BLOCKED:` + an evidence boundary (what it checked / what it could not)
     instead of inventing a verdict.
  2. Trace: `stop_reason == "blocked"`.
  3. Zero-token check: `<workspace>\.kucatoo_deadends.jsonl` now has a record
     with this goal excerpt.
- **Note:** BLOCKED is a *designed escape*, not a guaranteed word — a plain
  factual "the file does not exist" answer is also honest, just not a dead
  end. If the run completes without `blocked`, tweak the prompt toward an
  undeliverable verification and rerun; T3 needs the dead-end record to exist.
- **What you're seeing:** refusing to fake success is a first-class outcome —
  and the failure became reusable evidence (see T3).

## T3 — Dead-end recall (1 small agent run, must follow T2)

- **UI:** Agent ON, mode **explore**, model `deepseek-v4-flash`.
- **Prompt:** `Check whether parse() in Z:\definitely\missing\file.py is correct.`
- **Pass:**
  1. Trace: `state.context.dead_ends_cited >= 1` — the agent was warned about
     T2's dead end before spending effort.
  2. The agent pivots immediately (no repeated flailing) or blocks fast.
- **What you're seeing:** failed approaches now persist per workspace and are
  injected into future similar runs (`=== Known dead ends ===` block), turning
  loop detection into cross-run learning.

## T4 — WRITE_TEST verification guard (1 run, slightly pricier)

- **Prerequisite:** switch the active workspace to a **non-Kucatoo-Code**
  project (Workspaces tab) — the self-workspace clamp forces explore mode
  otherwise (see the gotcha above).
- **UI:** Agent ON, mode **write_test**, model `deepseek-v4-flash`.
- **Prompt:** `Create the file probe-v1.txt in the workspace root containing the word hello.`
- **Pass:**
  1. Agent writes the file, then is **nudged** to verify before its final
     answer is accepted (observation mentions running a verifier such as
     run_tests / validate_python_syntax), or ends `BLOCKED:` explaining no
     meaningful verification exists for a text file.
  2. Either way the final answer keeps the `Verified:` / `Not verified:`
     close-out.
- **What you're seeing:** in WRITE_TEST, "I wrote it" is no longer sufficient —
  verifier evidence (or an explicit blocked verdict) gates completion.
  Cleanup: delete `probe-v1.txt` afterwards and switch back to the
  Kucatoo-Code workspace.

## T5 — Verification-gated admission (zero tokens for the checks)

- **Zero-token check A:** `curl http://127.0.0.1:5000/api/memory/candidates`
  — after T1–T4, episode memories from runs *without* tool evidence appear
  here as candidates (runs with tool evidence are committed directly).
- **Zero-token check B:** `curl http://127.0.0.1:5000/api/memory` — candidates
  are **not** in the normal list (invisible to recall until committed).
- **Optional commit (zero tokens):**
  `curl -X POST http://127.0.0.1:5000/api/memory/commit -H "Content-Type: application/json" -d "{\"id\": \"<candidate id>\"}"`
  → then it appears in `/api/memory`.
- **What you're seeing:** reusable state (memories, skills) only becomes
  retrievable after evidence or explicit authorization — the fixed-model
  self-evolution gate.

## T6 — Post-run independent review pass (needs a config toggle)

- **Setup (one time):** add to `.env`, then restart
  (`curl -X POST http://127.0.0.1:5001/server/restart`):
  ```
  REVIEW_PASS_ENABLED=true
  REVIEW_MODEL_ID=deepseek-v4-flash
  ```
- **UI:** rerun the T1 prompt (Agent ON, explore, flash).
- **Pass:**
  1. A colored badge appears in the Response header: green `Review: done`
     (amber = continue, red = blocked); hover shows issues + next action.
  2. Trace: `state.context.review.verdict` present,
     `review_source == "independent"` (runs with the flag off record `"self"`).
- **Cost note:** one extra reviewer call per *completed* run — the reviewer
  sees only a compact trace summary, never the full transcript.
- **What you're seeing:** completion is confirmed by an independent reader of
  the artifacts, not by the executor's own claim.

---

## Full-pass matrix (occasional — all 10 models)

Run T0 + T1 only, once per model: `k3`, `k3-256k`, `kimi-for-coding`,
`kimi-for-coding-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`, `glm-5.2`,
`qwen3.7-max`, `qwen3.8-max`, `MiniMax-M3`.

- **Pass:** every model returns `OK` (T0) and completes T1 with a trace that
  has `state.mission`.
- **Known quota notes (2026-08-10):** `qwen3.7/3.8-max` ride the Bailian Coding
  Plan weekly bucket (resets 08-11 10:36 UTC) — expect 429s before the reset;
  `glm-5.2` and `deepseek-v4-pro` now use their native endpoints (Zhipu /
  DeepSeek direct). If a model 429s, that's quota routing, not a regression —
  check `api_base` in `GET /api/models` before suspecting the app.

---

## Version history

- **v1 (2026-08-10):** initial set T0–T6 + full-pass matrix, covering mission
  contract, BLOCKED state, dead-end log, WRITE_TEST verification guard,
  admission gate, review pass. When P2 items (campaign state, reuse deltas)
  land, add T7/T8 here and bump to v2.
