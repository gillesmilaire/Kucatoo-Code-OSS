# Plan: Architecture Opportunities — deepseek-harness review mapped to Kucatoo-Code

**Date:** 2026-08-15
**Status:** PARTIALLY IMPLEMENTED — Tier-1 milestone + quick wins + §2.4 landed
(§2.1 prompt-section pipeline, §2.3 use_skill + catalog + SkillDAG demotion, §2.4 session
event log, §3.1 memory rerank, H7/H8 wiring via providers, §4.1 quality configs, §4.2
hygiene; plus the 2026-08-15 embedding cold-start fix). Remaining: §2.2 loop
consolidation Phase 2 (single loop engine), §3.2 subagent seam,
§3.4 stress tier, §2.4 session forking, §4.3 monolith decomposition — see the sequencing table in Part 6.
**Method:** Full review of the [deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) (dsh) README + `docs/architecture.md`, mapped against a full audit of this tree (all 8 `model_harness/` subsystems, web layer, tests, plans, `Current-State-App.md`, `MCP-Arc.md`, `guidance-library/` PRDs). All file/line citations below were verified against source on 2026-08-15.
**Effort scale:** S = ≤ 1 day · M = 2–5 days · L = 1–2+ weeks

---

## Part 1 — Executive summary

### What dsh is

deepseek-harness is DeepSeek's open-source agent harness built on **Cordis**, a
plugin-runtime framework. Its headline ideas:

| dsh pattern | What it means there |
|---|---|
| Everything is a plugin | No privileged core — model adapter, tool registry, session log, even the agent loop are plugins whose registrations unwind on unload |
| Event-sourced session log | The append-only log is the *sole* source of model context; history is a derived projection. Invariant: "model-visible means logged" |
| Prompt-section assembly | `core/system-prompt` collects prompt sections from plugins rather than one inline string build |
| Waterfall middleware | `agent/pre-step`, `agent/request`, `tools/pre-execute`… hooks with `next()` delegation around every request and tool execution |
| Seam-based capability swap | One provider interface swap (e.g. sandbox) cascades across every dependent tool |
| Quality automation | jscpd (copy-paste detection), knip (dead code), lefthook (git hooks), unit/e2e/perf/stress test tiers, BENCHMARK.md tracking |

### Where Kucatoo already matches or exceeds dsh

Honest accounting first — much of this codebase needs no inspiration from dsh:

- **Fail-open discipline** everywhere (memory recall, SkillDAG, dead-ends,
  project-rules block can never break the query path) — dsh achieves similar
  robustness through plugin isolation, but Kucatoo's is explicit and tested.
- **Verification-gated admission** (`candidate` → `commit`) applied uniformly
  to both skills and memories. dsh has no equivalent; this is a Kucatoo
  original and worth keeping.
- **Provider mesh** with strategy routing, exponential-backoff fallback chain,
  reactive circuit breaker, capability-aware 400 degradation, and cost
  tracking — more provider-aware than dsh's pluggable adapters.
- **Testing**: 105 files / ~2,170 tests, fully offline, with subprocess fakes
  for MCP/LSP. dsh's test tiers are broader (perf/stress) but Kucatoo's
  offline-first discipline is stronger for a solo-maintained project.
- **Documentation**: diff-maintained wiki with `sources:` front matter,
  AUTO tables generated from live code, and an honest `Current-State-App.md`
  audit. dsh's docs are good; this hygiene is better.
- **Interactive ergonomics**: mid-run steering, permission gating with
  auto-approve, budget-extension "Continue" with full resume, honesty guards
  (file-action, verification) tuned against observed model failures.

### The four structural debts (where the opportunities concentrate)

1. **`agents/base.py` is a 1,786-line god class.** `_think()`
   (`model_harness/agents/base.py:927`) is the single injection point for 6+
   optional context blocks — it has become the bottleneck every new feature
   must squeeze through.
2. **Duplicated agent loops.** `react.py` (799) and `reflective.py` (951)
   duplicate the entire run scaffolding; the ~10-line "You claimed the task is
   done…" guard is copy-pasted **twice inside each file**
   (`react.py:428` and `react.py:527`; `reflective.py:514` and
   `reflective.py:611`).
3. **Implemented-but-unwired subsystems.** `domains/` (952-line knowledge
   base) and `user_profiles/` (802-line system + auto preference learning)
   are built, tested, and *not connected to any prompt* — stated explicitly
   in `PROJECT_RULES.md`.
4. **Non-durable sessions.** `web/sessions.py` `ChatSessionStore` (line 27)
   and `AgentMessageStore` (line 89) are in-memory with a 2h TTL — a restart
   loses agent history even though everything else persists.

---

## Part 2 — Tier 1: High-leverage structural opportunities

Each item: current state → dsh pattern → proposed change → payoff → effort/risk.

### 2.1 Prompt-section pipeline (unblocks two whole phases)

**Current state.** `BaseAgent._think()` (`agents/base.py:927`) assembles the
system message inline: agent prompt + mode-policy addendum + model-profile
mode addendum + environment context ("lazy recon") + cached `PROJECT_RULES.md`
block (3,500-char cap) + mission contract + dead-end recall + episodic memory
recall (top-5, 600-token cap) + SkillDAG enrichment. Every block is
fail-open, but every *addition* means editing the god class.

**dsh pattern.** `core/system-prompt` — plugins contribute prompt sections;
assembly is a separate, dumb mechanism. Adding a context source never touches
the loop.

**Proposed change.**
- Define a `PromptSectionProvider` protocol (fits the existing
  `core/interfaces.py` Protocol style):

  ```python
  class PromptSectionProvider(Protocol):
      name: str                      # "memory_recall", "project_rules", ...
      order: int                     # stable assembly order
      token_budget: int              # per-section cap, enforced centrally
      async def build_section(self, ctx: RunContext) -> str | None: ...
  ```

- Migrate each existing `_think()` block into one provider (env recon,
  project rules, mission contract, dead-ends, memory recall, SkillDAG,
  model-profile addenda). The assembler concatenates in `order`, enforces
  per-section budgets, and fail-opens per provider.
- Register providers through `harness.use()` / `factory.py` exactly like the
  other 8 subsystem slots — no new concept.

**Payoff.**
- **Directly unblocks wiring `domains/` and `user_profiles/`** — each becomes
  one small provider instead of a surgical edit to `base.py`. That converts
  two finished-but-idle subsystems (H7 + H8) into user-visible capability.
- `base.py` sheds several hundred lines; every context source becomes
  independently unit-testable; the token-budget knob the profile-optimization
  loop tunes gains a new, cheap lever (section budgets as profile fields).

**Effort:** M (protocol + assembler + migrating ~7 blocks + wiring 2 new
providers + tests).
**Risk:** low — behavior-preserving migration, each block already isolated
by try/except; golden-prompt tests can lock the assembled output before/after.

### 2.2 Agent loop consolidation (kill ~800 duplicate lines)

**Current state.** `react.py:133` `run()` and `reflective.py:255` `run()`
duplicate: `prior_messages` resume seeding (`react.py:157`,
`reflective.py:278`), `_count_successful_writes()` (`react.py:197`,
`reflective.py:307`), cap pre-warnings, step-budget notices, mid-run
instruction drain, file-action guard text (×2 per file — four copies total),
loop detection, exact-repeat cache, and `_budget_warned` bookkeeping. A bug
fixed in one loop silently persists in the other. `planning.py` (417) carries
a third partial copy in its orbit.

**dsh pattern.** One `core/agent-loop` plugin drives every agent; variation
enters through waterfall hooks (`agent/pre-step` can rewrite or reject a
step) rather than copy-pasted loops.

**Proposed change.**
- Extract a shared **`AgentLoopEngine`** into `agents/loop.py`: owns the
  step loop, cap handling, resume, budget notices, repeat-cache, loop
  detection, guard invocations, and event yielding.
- Agent types become thin strategies: `react` supplies THINK/ACT/OBSERVE
  step semantics; `reflective` adds a REFLECT phase via a
  `post_step_hook`/`step_plan` extension point; `planning` supplies a
  plan-first phase. Target: each agent file ≤ ~250 lines of genuinely
  distinct behavior.
- Keep the public surface identical (`AgentStep` events, `stop_reason`,
  `resumable`) so `web/routes_query.py`, teams, and tests are untouched.

**Payoff.** Four copies of the honesty guard become one; the Continue/resume
machinery has one home; new agent behaviors (e.g. a dsh-style
turn-stopping veto, or a planning variant) become a hook, not a fork.
Notably, jscpd-style copy-paste detection (Tier 3, §4.1) would have flagged
this debt years earlier — worth adopting together.

**Effort:** M–L (extraction is mechanical; the risk is behavioral drift
between loops, some of it *intentional* — e.g. reflective's extra phases).
**Risk:** medium — mitigate with event-sequence golden tests per agent type
captured from the current implementations *before* extraction; run the
existing eval suites (`run_evals.py --demo`) as a smoke gate.

### 2.3 Skill auto-invocation (skills are currently invisible to the model)

**Current state.** The skills subsystem is complete — registry with
semver/SHA256 signatures, sandboxed executor, composite/conditional
dispatch, admission gates — but it has **no model-facing path**: skills run
only via `POST /api/skills/execute` from the web Skills tab, or through the
(disabled) SkillDAG sidecar. The agent never learns skills exist.

**dsh pattern.** Model-facing capability = a tool on `ctx.tools`. There is no
"manual-only" capability class; if the model should use it, it's a tool.

**Proposed change.**
1. Register a **`use_skill` tool** (via the existing `tools/registry.py`
   decorator pattern): args `skill_id`, `params`. Dispatch through
   `SkillLibrary`/executor unchanged — so timeouts, Jinja sandboxing,
   composite recursion limits, and AGENT-skill subagent spawning all apply
   for free.
2. Inject a **compact catalog block** into the system prompt via the §2.1
   provider mechanism: committed skills only (admission gate already
   enforces candidate invisibility), name + one-line trigger description +
   params summary, with a token cap (~300 tokens).
3. Add per-mode policy: `use_skill` marked `read_only=False` so EXPLORE mode
   rejects composite skills that write; confirmation follows the underlying
   tools' own gates.

**Payoff.** Converts the skills subsystem from a UI demo into agent
capability — the stated goal of Phase 6. Also gives the eval suite a new
measurable axis (`tool_sequence` expectations exercising skills).

**Effort:** M (tool + catalog provider + policy wiring + tests).
**Risk:** low-medium — worst case the model misuses a skill; bounded by
existing per-skill timeouts, confirmation gates, and the admission gate.

**Sub-decision: SkillDAG's fate.** Current state: external sidecar,
`SKILLDAG_ENABLED=false` (`.env:83`), cold-start flakiness (first search can
blow the 5s timeout), mining needs server-side keys, and the A/B eval arms
in `eval_results/` show **no pass-rate difference** (10/10 both arms, on-arm
slightly *more* tokens). Recommendation: **demote to maintenance mode** —
keep the fail-open integration code, stop investing, and let `use_skill` +
the catalog block (in-process, always warm) own skill discovery. Revisit
only if the graph grows a capability the registry can't express (conflict
edges could later become a `skill_conflicts` catalog field).

### 2.4 Session event log (durable sessions + replayable trajectories)

**Current state.** `web/sessions.py` holds `ChatSessionStore` (20 turns) and
`AgentMessageStore` (full agent history for resume-after-cap) **in memory**
with 2h idle TTL — a restart loses both. Query history persists only as
`data/history.jsonl`; eval trajectories are captured ad hoc by the eval
runner; trace analysis works off separate trace files.

**dsh pattern.** The append-only **session log is the single source of
truth**; message history, transcripts, resume, and forking are all derived
projections ("model-visible means logged" is enforced at runtime).

**Proposed change.**
- Introduce a `SessionEventLog`: one append-only JSONL file per session
  under `<DATA_DIR>/sessions/<id>.jsonl`, event types mirroring the existing
  SSE vocabulary (`user_message`, `assistant_chunk`/`assistant_message`,
  `tool_call`, `observation`, `permission_request/response`, `cap_stop`,
  `run_done`, …).
- `ChatSessionStore`/`AgentMessageStore` become **derived views** (cached
  projections over the log) with the same APIs; resume-after-cap reads the
  log instead of process memory. Compaction/rotation: cap file size with a
  `session_compacted` event.
- Later (cheap once the log exists): **session forking** — copy the log up
  to an event boundary into a new session id (dsh's `fork(source,
  boundary)`), enabling "retry from step 5" in the UI and re-running eval
  trajectories with a different model/profile.

**Payoff.** Restarts stop losing state; transcripts/traces/eval trajectories
become *one* mechanism instead of three; the profile-optimization loop gains
real replay data (`evals/diagnosis.py` can consume the same event stream);
groundwork for A/B "same task, two profiles" runs.

**Effort:** M for the log + views; forking is a separate S afterwards.
**Risk:** low — purely additive persistence behind unchanged store APIs;
write path is one JSON append per event (already the shape of
`data/history.jsonl`).

---

## Part 3 — Tier 2: Subsystem improvements

### 3.1 Memory recall: cross-tier reranking + embedding cleanup

**Current state.** `MemoryManager.recall()` (`memory/manager.py:176`) merges
tier results "preferring STM > MTM > LTM" (AC-4.17) and dedupes — tier order
is the sort key, so a weak STM substring hit outranks a strong LTM semantic
hit once `top_k` cuts. Two embedding modules coexist (`memory/embedding.py`
shim + `memory/embeddings.py` canonical). MTM semantic search scans only the
500 most recent embedded rows.

**Opportunity.**
- Rerank the merged candidate set by **normalized similarity** (min-max
  normalize per tier before merge, keep tier preference only as a
  tie-breaker) — preserves AC-4.17's intent (recency-first) while letting
  genuinely relevant LTM memories surface. Small, isolated, testable
  change; `test_recall.py`'s paraphrase cases are the ready-made
  acceptance test.
- Fold `embedding.py` into `embeddings.py` (one release with a deprecation
  shim), and document the MTM 500-row ceiling in
  `docs/wiki/memory-workflows.md` — or move MTM semantic search onto the
  existing Chroma collection if the ceiling ever bites.

**Effort:** S (rerank + tests) + S (consolidation). **Risk:** low.

### 3.2 Subagent seam + Task tool (the model can't delegate)

**Current state.** Two delegation mechanisms exist — `teams/orchestrator.py`
(a fixed planner→coder→reviewer→tester pipeline) and AGENT-type skills
(executor spawns a child agent) — but a running agent **cannot spawn a
subagent mid-run**; delegation is either a whole-team job or a pre-authored
skill. Nothing like dsh's subagent provider seam.

**Opportunity.**
- Define an `ISubagentProvider` protocol (spawn(goal, tools, mode, budget) →
  result) with the current AGENT-skill path as the first implementation and
  the teams pipeline as a consumer rather than a parallel universe.
- Expose a **`task` tool** to the agent: "run this scoped goal as a child
  agent with these tools and this budget, return its final answer."
  Budget-aware (child caps drawn from the parent's remaining budget — the
  cap machinery already exists), mode-inheritable, and naturally gated by
  the existing confirmation flow.

**Payoff.** Big-box tasks ("audit all routes for X") stop burning the
parent's context window; teams and skills share one delegation spine;
matches the capability set of every frontier harness (dsh, Claude Code).

**Effort:** M. **Risk:** medium — runaway recursion (bound: depth 1, child
budget ≤ parent remainder), permission inheritance (child mode ⊑ parent
mode) — both enforceable at the existing executor gates.

### 3.3 MCP completion (finish the locked arc)

**Current state.** `MCP-Arc.md` (status: Locked) specifies in-process core +
MCP satellites. The **client** is done and tested — but stdio-only
(`mcp/transports.py`), and **no satellite exists**: H6-skills/H7-domains
servers were never built; `WFStepType.SKILL`'s remote fate and the
SkillDAG-server decision both remain open.

**Opportunity.**
1. **SSE/streamable-HTTP transport** (S) — unlocks hosted/remote MCP servers
   (the stdio-only limit bites hardest on Fly.io, where spawning local
   subprocesses per server is awkward).
2. **Build the first satellite: an H6 skills server** (M) — serves the
   committed skill catalog + execution over MCP. This closes three loose
   ends at once: proves the locked arc, gives `WFStepType.SKILL` its remote
   story, and becomes the natural distribution mechanism for third-party
   skills later.

**Sequencing note:** do §2.3 (`use_skill`) first — it delivers 80% of the
user value in-process; the satellite is the ecosystem play on top.

**Effort:** S + M. **Risk:** low (client bridge is fail-open by design).

### 3.4 Concurrency ceiling: measure before re-architecting

**Current state.** `web/runtime.py` runs **one asyncio loop on one daemon
thread** (line 64) serving all agent runs, streaming, the scheduler, and
health checks. Fine for single-operator use; a throughput ceiling for
multi-user SaaS ambitions (hosting tiers are on the roadmap,
`docs/plan/hosting-roadmap-2026-08-10.md`).

**dsh pattern.** Dedicated perf/stress test tiers + BENCHMARK.md — capacity
is a tracked number, not a surprise.

**Opportunity.** Before any re-architecture: a **stress test tier**
(`pytest -m stress`, excluded from default CI) that runs N concurrent
simulated agent runs against fakes and reports step latency degradation; a
`docs/benchmarks.md` tracking concurrent-run capacity per release. *Then*
decide between per-run task groups vs. a small loop pool with data, not
intuition.

**Effort:** S–M. **Risk:** none (measurement only).

---

## Part 4 — Tier 3: Hygiene & maintainability catalog

### 4.1 Quality automation (dsh's cheapest wins, Pythonized)

| Tool | dsh use | Kucatoo fit |
|---|---|---|
| **jscpd** | copy-paste detection across TS | Works on Python out of the box; a `.jscpd.json` with a modest threshold would have caught the react/reflective duplication early. Pairs perfectly with §2.2. |
| **vulture** | knip (unused exports) | Finds dead code — `Current-State-App.md`'s dead-code list (`check_circular_dependency`, `SkillTimeoutError`, unread DTO fields) would fall out automatically. |
| **lefthook** | git hooks | Cross-language; wire `pytest tests/ -q -m "not slow"` + jscpd + vulture as pre-commit. |
| **Stress tier** | vitest-stress | See §3.4. |
| **BENCHMARK.md** | perf/eval tracking | A `docs/benchmarks.md` fed by the stress tier + `eval_runs/` history. |

**Effort:** S total. **Risk:** none.

### 4.2 Repo hygiene (mostly catalogued already in `Agentic-sdlc.MD` Tier 4)

- Committed runtime debris: `20260809_221605_manual_save.trace.txt` (94 KB),
  `.kucatoo_deadends.jsonl`, `commit-1.md` — move to `data/` or delete;
  gitignore the patterns.
- Two virtualenvs in-tree (`venv/`, `venv311/`) — relocate outside the tree
  or gitignore; they bloat every grep/backup.
- Empty `schedules/` at root (real schedules live in `<DATA_DIR>/schedules`)
  — delete.
- **`Skills-Examples/` is misleadingly named** — it holds example *payloads*
  (arg dicts for the web panels), not skill definitions (which live in
  `model_harness/skills/catalog.py` + `<DATA_DIR>/skills` YAML). Rename to
  `example-payloads/` or fold under `tests/fixtures/`.
- `eval_results/` ad-hoc JSONs → fold into the structured
  `<DATA_DIR>/eval_runs/` store the report module already defines, so the
  optimization loop has history to diagnose.

**Effort:** S. **Risk:** none (check nothing references the moved paths —
`routes_skill_examples.py` seeds from `Skills-Examples/`).

### 4.3 Monolith decomposition (queue, don't rush)

- `web/routes_query.py` (1,507 lines) mixes HTTP parsing, guest/trial/billing
  gates, SSE generation, agent wiring, and stats recording. Split: gates →
  middleware/decorators; `_agent_run_async` wiring → its own module; stats →
  the events it already emits. **Effort M**, do opportunistically when §2.4
  touches the same seam.
- `static/js/app.js` (7,816 lines) + `templates/jobs.html` (1,631) — no
  bundler today. A no-build ES-modules split (`<script type="module">`)
  along tab boundaries is the low-risk path. **Effort M–L**, cosmetic
  payoff only; keep behind the structural work.
- Fossilized bug commentary (`reflective.py:186` "BUGFIX: Initialize raw…")
  → convert to tests or delete. The legacy in-Flask `/ws/voice` proxy
  coexisting with its `:5002` replacement (`web/voice_ws_server.py`) →
  delete the legacy path once the wiki confirms no client uses it.

---

## Part 5 — What NOT to adopt from dsh

Explicitly declining these, with reasons:

1. **A Cordis-style "everything is a plugin" runtime kernel.** Kucatoo's
   Protocol slots + `factory.py` DI *already are* the seams needed at this
   scale — the harness loop, providers, tools, memory, skills are all
   swappable via `harness.use()`. A registration/effect-unwinding runtime
   adds a conceptual layer (and a dependency) with no payoff for a
   single-maintainer Python codebase. Adopt the *patterns* (§2.1, §2.2,
   seams), not the kernel.
2. **Layered patchable composition** (profiles/bundles/`cordis.patch.yml`).
   Solves a problem Kucatoo doesn't have — third parties composing their own
   harness distributions. `HarnessConfig` YAML + `config/model_profiles/`
   JSON already cover the real configuration surface.
3. **TS-monorepo tooling specifics** (pnpm workspaces, tsdown, oxlint). The
   *categories* map (§4.1); the tools don't.
4. **Plugin marketplace discoverability** (`dsh-plugin` topic). Premature —
   revisit after §3.3's satellite exists, if ever.

---

## Part 6 — Sequencing recommendation

### Dependency-ordered plan

| # | Item | Depends on | Effort | Why this order |
|---|---|---|---|---|
| 1 | §2.1 Prompt-section pipeline ✅ 2026-08-15 | — | M | Unblocks #2/#3 and activates idle H7/H8 subsystems; every later context source lands as a provider |
| 2 | §2.3 Skill auto-invocation (+ SkillDAG demotion) ✅ 2026-08-15 | §2.1 (catalog block) | M | Highest user-visible payoff per day; converts Phase 6 into real capability |
| 3 | §2.4 Session event log ✅ 2026-08-15 (forking deferred) | — (parallel-safe with 1–2) | M | Durable sessions; replay data feeds the profile loop; do before expanding eval trajectory capture |
| 4 | §2.2 Agent loop consolidation ◐ Phase 1 done 2026-08-15 (shared scaffolding: guard/nudge texts, rejection flow, resume seeding, terminal + cap-synthesis helpers; −223 net lines; guard text drift unified). Phase 2 COMPLETE 2026-08-15 (second commit window): AgentLoopEngine (agents/loop.py) is the single driver; react/reflective are strategies (decode flags + post_observe); all intentional differences preserved as named strategy attrs; 2452 tests + eval demo green | golden tests first | M–L | Structural debt with drift risk; do once #1 has shrunk `base.py`, so the extraction is smaller |
| 5 | §3.1 Memory rerank + embedding cleanup ✅ rerank 2026-08-15 | — | S | Quick win, any time |
| 6 | §3.3 MCP SSE transport + skills satellite ✅ 2026-08-15 | §2.3 desirable | S + M | Ecosystem play after in-process skills work |
| 7 | §3.2 Subagent seam + `task` tool | §2.2 (clean loop) | M | Needs the consolidated loop's hooks to be clean |
| 8 | §3.4 + §4.1 Benchmarks & quality automation ✅ 2026-08-15 (stress tier `-m stress`, baseline in docs/benchmarks.md) | — | S–M | Adopt jscpd/vulture *before* §2.2 to guard the refactor |
| 9 | §4.2 Repo hygiene ✅ 2026-08-15 | — | S | Any afternoon |
| 10 | §4.3 Monolith decomposition | opportunistically | M–L | Ride along when adjacent seams are touched |

### Quick wins (one day total)

1. §3.1 memory rerank + `test_recall.py` acceptance (S)
2. §4.1 jscpd + vulture + lefthook wired into CI (S)
3. §4.2 repo-hygiene sweep (S)
4. §2.3's SkillDAG demotion decision recorded in `MCP-Arc.md` (memo only)

### Suggested first milestone

**"Model-visible capability" milestone** = #1 + #2 + #5 (+ quick wins):
after roughly two focused weeks, the agent can *see and use* skills, domains,
and user preferences in every prompt, memory recall ranks by relevance, and
two idle subsystems start earning their 1,750 lines of tests.

---

## Sources

- dsh: `README.md`, `docs/architecture.md` (reviewed 2026-08-15)
- This tree: `README.md`, `AGENTS.md`, `PROJECT_RULES.md`, `Current-State-App.md`,
  `MCP-Arc.md`, `Agentic-sdlc.MD`, `App-Review-v1.md`,
  `docs/plan/*.md`, `docs/wiki/*`, `guidance-library/Model-Harness_*.md`,
  `model_harness/**` (spot-verified citations),
  `eval_results/*.json`, `tests/` inventory.
- Verified line citations include: `agents/base.py:927,1053,1538`;
  `agents/react.py:133,157,197,428,527`; `agents/reflective.py:186,255,278,307,514,611`;
  `web/routes_query.py:286`; `web/sessions.py:27,89`; `web/runtime.py:64`;
  `memory/manager.py:176`; `.env:44,83`.

---

## Appendix: §2.2 Phase 2 remainder — loop-engine design (2026-08-15)

Goal: ONE `AgentLoopEngine.run(agent, goal, **kwargs)` driver in
`agents/loop.py`; agent classes become strategies supplying hooks.
Everything below is from the line-level Phase-1/2 reads — the next
session can execute mechanically.

### Already centralized in BaseAgent (do not re-extract)
`_seed_run_messages`, `_reject_with_observation` (+ guard/nudge texts),
`_complete_terminal_step`, `_synthesize_cap_failure`,
`_run_time_cap_gate`, `_run_step_cap_gate`, `_step_budget_notices`,
`_drain_pending_instructions`, `_check_budget` offer-flow.

### Driver skeleton (identical in both loops today)
```
state/model overrides → seed messages → step_0 yield → while True:
  [time gate] → [step gate] → step_num += 1 → try:
    budget notices (+ephemeral removal) → drain instructions → THINK
    → notices/compaction/memory surfacing → token-budget offer-flow
    → parse tool calls → STRATEGY.decode(thought, calls)   # ← hook
    → ACT: repeat-cache → loop-detect → pre-tool steer → execute
       → read-cache invalidation → history append
    → STRATEGY.post_act(...)                                 # ← hook
  except → failed-step feedback  → [cap-exhausted synthesis → finalize]
```

### Strategy hooks (agent subclasses provide)
- `think_postprocess(thought)` — reflective: strip/dedup reflections
- `decode(thought, parsed_calls, goal)` → Terminal(final, kind)
  | Guard-Reject | Markup-Nudge | Act(tc) — react checks BLOCKED
  BEFORE FINAL_ANSWER; reflective checks it inside the no-tool branch
  (PRESERVE the difference)
- `act(...)` — react: for-loop-first-call w/ ACTING yields; reflective:
  first call, single yield after reflection (PRESERVE)
- `post_act(...)` — reflective: REFLECT call, retry/change_plan/blocked/
  complete handling; react: no-op
- `records_failed_calls` — False in reflective (retry re-executes);
  True in react (PRESERVE)

### Invariants the verification protocol must prove unchanged
1. Same AgentStep event sequences per agent type (golden traces: run
   the scripted suites and diff step status/output streams before/after)
2. stop_reason values per path (completed/blocked/max_steps/max_tokens/
   max_time)
3. Resume seeding + `[CONTINUING AFTER A CAP]`
4. Repeat-cache policy difference (above)
5. Verification protocol: full suite (2,452) + eval demo + one live
   bakery-style run per agent type.

Estimated effort: M (a focused half-day); risk contained by the hooks
list above — every genuinely-shared block already lives in BaseAgent.
