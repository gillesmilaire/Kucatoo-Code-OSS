# Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Reading Notes & Kucatoo-Code Improvement Analysis

**Document version:** v3
**Prepared from:** the attached PDF (see [Source / References](#4-source--references))

---

## 1. Summary

### 1.1 What the paper is

*Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Verification-Guided Persistence, Pivoting, and Runtime Self-Evolution* (Li, Wen, Fan et al.; Microsoft + Shanghai Jiao Tong University + collaborators; arXiv:2608.05144v1 [cs.AI], 5 Aug 2026) is a technical report describing **Argus**, a persistent, self-evolving agentic runtime for long-horizon reasoning tasks (software repair, GPU kernels, model training, research, proofs, chip design, materials science).

### 1.2 Central thesis

Long-horizon reasoning is **not** about pushing farther along a fixed route. A capable runtime must:

- **persist** while evidence supports the current approach,
- **pivot** when measurements expose a failed route, hidden constraint, or misspecified objective,
- and make every pivot **indistinguishable from rationalized failure** — i.e., every material change of objective or route must be *evidence-backed, role-gated, and recorded*.

Unrestricted pivoting equals goal drift, so Argus makes **verification the mechanism that separates legitimate pivoting from drift**, rather than a quality filter applied after execution.

### 1.3 Architecture (what Argus actually is)

- **Four model-driven roles with separated authority** (Table 1):
  - **Manager** — anchors the standing intent and campaign state; the *only* role that changes campaign Stage or routing policy.
  - **Planner** — decomposes current state into bounded tasks/dependencies; authors task specifications and stage checklists (cannot certify a mission).
  - **Engineer** — implements and evaluates one bounded round; may self-review only allowed low-risk work with a passing verifier.
  - **Reviewer** — independently inspects artifacts and execution records when required or requested; issues structured verdicts `done` / `continue` / `blocked`.
- **Three planes** (control / execution / records): scheduling, work, and record-keeping are separable; the record plane stores an **append-only typed trace** and never decides scientific completeness.
- **Bounded missions over durable project state**: the long-lived object is the *campaign* (persisted identity, objective, state), not a provider transcript. Missions have explicit outcomes; assignment is transactional; resumption happens from committed campaign state (a shared `CHECKPOINT.md`), with fresh model sessions per round.
- **Working contract** `Kt = (ι, ot, ct, vt)`: standing user intent ι (must be preserved), operational objective oₜ, known constraints cₜ, verification criteria vₜ — plus `Xt`, the user-visible clarifications/priorities/unresolved questions. A material refinement goes through the analytical `ManagerAdmit(Xt, Kt, K′t, et, rt, ut)` operator: proposed contract + evidence + recorded admission outcome + authorized user/Manager decision. Evidence that does not justify a change leaves the contract unchanged.
- **Verification-gated fixed-model runtime self-evolution**: model weights stay fixed (θₜ₊₁ = θₜ); what evolves is persistent state `Ht = {Memory, Skills, Tools, Verifiers, Routing}`. Candidate updates (memories, skills, procedures, verifiers, routing decisions, **rejected routes**) become reusable only after (1) a trajectory produces them, (2) a responsible role checks them against artifacts and task-native evidence, (3) an authorized owner commits/revises/rejects, and (4) a later mission actually retrieves them. Different surfaces have different owners (memory/skills → Reviewer commit; tools → system config; verifiers → Planner with Reviewer feedback; routing → Manager; tasks → Planner-authored, Scheduler-committed).
- **Stopping discipline**: the runtime withholds completion when evidence is insufficient — 35 SWE-Bench Pro tasks received `blocked` verdicts rather than unsupported completions; it also refuses to continue on underspecified objectives (surfacing constraints the user hadn't stated).

### 1.4 Theory (process → capability)

- **Dense-intelligence tasks** satisfy T1 *invention* (not retrievable), T2 *long horizon* (many dependent iterations), T3 *verifiability* (a task-native evaluator exists).
- **Dense-intelligence density** ρI(T) = token rate × reasoning-efficiency ηr × action-efficiency ηa × verification-efficiency ηv (Eq. 4–5) — explicitly stricter than token throughput: repeated reads, activity without artifact change, or unchecked claims contribute little. Efficiency is attributed as *direct* vs *auxiliary* vs *failed/no-op* work.
- **Process-data dominance** (Eq. 10, Prop. 1): a typed process record `Dprocess = {(s,a,e,r,ΔH)}` is Blackwell-information-superior to the final artifact alone — every policy on the artifact can be reproduced from the record, not vice versa. Hence **failed branches belong in the compression when they change the next optimal action**. An append-only event tape (informative) coexists with a bounded reviewed checkpoint (decision-useful compression under a context budget).
- **Reuse value** `GL(ΔHt)` (Eq. 13): retained state only *compounds* if it reduces future task risk/cost; `GL < 0` is negative transfer. "Compounding intelligence" is treated as a counterfactual claim, not monotone rhetoric.
- **Review as selective error correction** (Eq. 15): by Bayes' rule, if Reviewer sensitivity α > false-acceptance rate β, accepted state is more precise than the proposal stream — review is an error-correction channel, not commentary.

### 1.5 Results (all in task-native units; not cross-normalized)

| Arena | Argus result | Reference comparison |
|---|---|---|
| SWE-Bench Pro (731 tasks, GPT-5.5/xhigh via Copilot) | ≈78% accuracy | Direct Copilot ≈59%; 1.41× aggregate tokens |
| SOL-ExecBench (GPU kernels, B200) | global #6, 2× #1, 7 top-3 | two head-to-head wins over Recursive |
| nanochat B200 (5 min) | 0.9636 BPB | human best 0.9646 |
| nanochat H100 | 0.9855 BPB | human best 0.9879 |
| nanoGPT speedrun (8×H100) | 79.77 s | same-device human 80.18 s |
| AARRI-Bench (82 research tasks) | 63/82 = 76.8% | paper best 68.3% |
| Math-Reasoning Data (AIME-style) | 28.0 pass@4−pass@1 gap | Arbor 20.83 / Claude 8.33 / Codex 6.25 |

- **Longitudinal self-evolution (Argus-only, observational)**: of 731 tasks, 466 (63.7%) invoked the independent Reviewer, 265 (36.3%) used Engineer self-review; Reviewer-routed tasks consumed 2.75× tokens and 1.80× time (routing selects harder work). 388 accepted on first review, 43 got revision requests → 34 later passed the official verifier (79.1%) and 22 completed the strict continue→revision→done loop (51.2%); 35 were declared `blocked`. Mature Waves W19–22 used **21% fewer solve input tokens and 15% less active time per task** than startup W1–6 (W13–18 hit −50% tokens but +time; W23–24 rebounded on difficult tasks) — non-monotone, no causal claim.
- **Mathematical vertical** (Erdős–Gyárfás): 18 bounded missions; one falsified route retained (24-vertex witness killed a proposed reduction) + six proof-backed frontier updates (threshold strengthened 28→26, 27→25; two bridge lemmas). Efficiency attribution: 56.0% reasoning / 55.4% verification / 55.6% action direct shares; strict density 5.95 vs inclusive 28.06 effective token-eq/s; event-history:checkpoint compression ratio ≈118,633×.
- **Six autonomous paper campaigns**: 640 campaign-hours, 254 bounded missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, 16 Stage rollbacks; 6/6 canonical pipelines reached submission (2 AAAI, 4 ACL formatted). Representative campaign: 7 no-go rollbacks prune weak method routes → pivot from positive method claim to a 4,500-row negative-results audit → 2 late submission rollbacks repair evidence without resetting research state.
- **Unforgiving external verifiers**: ACE-2 chip (Qwen2.5-0.5B W4A8 inference accelerator; SKY130 mapped synthesis + OpenSTA; certificate enumerates its own exclusions); MOF materials campaign — after removing a confound (integrator switch vs score change), plain **best-of-K beats the published Feynman–Kac steering at matched compute** (K=8: 55.21% vs 52.38%, p=0.0486); the admitted method is *simpler* than the published one it replaces.
- **Upstream adoption**: an Argus-optimized TileLang RWKV6 kernel was human-reviewed and merged into `fla-org:main` (FLA PR #1045, commit c70f11c). An in-progress GLM-5.2 run on Claude Code reached 70.94% on SWE-Bench Pro, showing runtime portability across backbone and surface.

### 1.6 Contributions (C1–C7) and limitations

Contributions: contract-based verified pivoting formalism (C1); typed, role-owned surfaces for contract refinement and state admission (C2); measurement of verification spend and non-termination (C3); six-project paper-production case study (C4); role-resolved mathematical trace (C5); seven-arena capability floor (C6); external upstream adoption (C7).

Key stated limitations: no prospective public user study of clarification quality; contract refinement can still fail (goal drift persists — Manager/operator can approve bad tradeoffs); verification is only as sound as its evidence boundary (the verifier itself can encode the wrong property); SWE-Bench longitudinal results are observational, not a matched frozen-state ablation; the paper case study doesn't establish acceptance/novelty or a zero-touch rate; one project exposed a real bug — a stale BLOCKED assurance snapshot lagging the completed canonical pipeline (derived certification state must be reconciled with authoritative state).

---

## 2. Terminology / Dictionary

| Term | Meaning as used in the paper | Where it appears |
|---|---|---|
| **Argus** | Autonomous Research Generation and Understanding System — the agentic runtime described by the report | Abstract, §1 |
| **Dense-intelligence task** | A task with high-frequency reasoning/tool use/verification over a continuous window, satisfying Invention (T1), Long horizon (T2), Verifiability (T3) | §3.1 |
| **Campaign** | The long-lived, persisted unit of work (objective, identity, state) that outlives individual missions and sessions | §3.1, §4.2 |
| **Bounded mission** | A unit of work executed against durable state with an explicit outcome (done/blocked/paused); continuity belongs to the campaign, not the session | §3.1, §4.2 |
| **Working contract Kt = (ι, ot, ct, vt)** | Standing user intent ι (never silently changed), current operational objective oₜ, known constraints cₜ, verification criteria vₜ at mission t | §1, §3.1 |
| **Xt (user decision state)** | User-visible clarifications, priorities, and unresolved questions | §3.1 |
| **ManagerAdmit** | Analytical operator `(Xt+1,Kt+1) = ManagerAdmit(Xt, Kt, K′t, et, rt, ut)` summarizing evidence- and authority-gated contract refinement; not one atomic API | §3.1, Algorithm 1 |
| **Goal drift** | The objective degrading toward whatever the executor can finish — the failure mode verification-gated pivoting prevents | §1 |
| **Verified pivot** | A change of route/objective supported by evidence, admitted through an explicit role boundary, and recorded | §1, §3 |
| **Manager / Planner / Engineer / Reviewer** | The four model-driven roles: objective & Stage authority / task decomposition / implementation & evaluation / independent inspection & verdicts | §1, §4.1, Table 1 |
| **Control / execution / records planes** | Separation of scheduling, work, and record-keeping; the records plane never decides completeness | §4.1 |
| **Verdict (done / continue / blocked)** | Structured Reviewer completion outcomes: accept / request revision with a grounded next action / declare cannot complete | §4.1, §4.3 |
| **Engineer self-review** | Allowed only for low-risk bounded work with a passing verifier; recorded as `review_source=engineer_self_review` | §4.1, §4.3 |
| **Independent Reviewer** | Mandatory or requested fresh-session review; cannot be waived for stage-closing/vertical-required tasks | §4.3 |
| **Strict Reviewer rescue** | An independent Reviewer `continue` followed by a later Reviewer `done` — recovery through the full review loop | §5.4, §6.2 |
| **Verification-gated admission** | A candidate update becomes reusable only after evidence checks + authorized commit (umbrella term) | §4.4 |
| **Verification-guided control** | The overall policy deciding whether to persist, stop, or pivot | §4.4 |
| **Fixed-model runtime self-evolution** | Model weights unchanged (θₜ₊₁ = θₜ); evolution happens in persistent state and control policy | §3.4, §4.4 |
| **Ht = {Memory, Skills, Tools, Verifiers, Routing}** | The persistent runtime state that later missions retrieve or obey; `U` is the partial update operator | §3.4, Table 2 |
| **CHECKPOINT.md** | The bounded shared working checkpoint containing durable state, evidence references, open questions, next step | §4.2 |
| **Event tape vs checkpoint** | Append-only full history (informative) vs bounded reviewed compression (decision-useful); both are kept | §3.7, §4.2 |
| **Typed trajectory / role-resolved trace φ(τt)** | Projection of a mission onto role-owned actions (mₜ, pₜ, xₜ, rₜ, ΔHₜ) | §3.10 |
| **Process-data dominance** | `Dprocess ⊋ Dfinal`: the typed process record is Blackwell-superior to the final artifact for downstream decisions | §3.7, Prop. 1 |
| **Verified exclusion / dead branch** | A falsified route retained with its evidence, so later missions avoid it and can cite it when pivoting | §3.5, §4.4 |
| **Dense-intelligence density ρI(T)** | Useful intelligence per unit wall-clock time: token rate × ηr × ηa × ηv | §3.3, Eq. 4 |
| **Efficiency factors ηr / ηa / ηv** | Fractions of reasoning/action/verification tokens converted into intended function; attributed as direct / auxiliary / failed-no-op | §3.3, Eq. 5 |
| **Reuse value GL(ΔHt)** | Discounted counterfactual reduction in future-task risk from an admitted state update; GL<0 = negative transfer | §3.8, Eq. 13 |
| **Verified reusable yield YPRI(W)** | Protocol-specific value per token combining immediate information gain and future reuse | §3.8, Eq. 14 |
| **Selective error correction** | Review as a Bayes channel: accepted state is more precise than proposals if sensitivity α > false-acceptance β | §3.9, Eq. 15 |
| **Task-native verifier / external grader** | The evaluator for a task (executable tests, formal checker, external validator) — the runtime doesn't own external ones | §3.1, §4.4, §6.8–6.9 |
| **Wave** | A sequential batch of tasks in the SWE-Bench Pro run (W1–6 startup … W19–22 mature, W23–24 late difficult) | §5.3 |
| **Solve input tokens / active workflow time** | Per-task resource measures (model calls incl. routing/skills/review vs orchestration-excluded active time) | §5.3, Eq. 18–19 |
| **Stage advance / rollback / no-go rollback** | Manager-controlled transitions over ordered stages (research→plan→benchmark→run→analyze→draft→review→submit); rollbacks to earlier stages are normal | §3.2, §6.7 |
| **Session roll** | Restarting/replacing a model session while preserving campaign state (89 occurred across six paper campaigns) | §6.7 |
| **Scope certificate / exclusions** | A certification that states not only what was verified but explicitly what it does *not* cover (ACE-2) | §6.8 |
| **Rtok** | Aggregate Argus-to-Direct-Copilot token ratio (≈1.41) | §5.2, Eq. 17 |
| **Confound removal** | Separating coupled changes (e.g., ODE→SDE integrator vs new score) before attributing an effect | §6.9 |

---

## 3. Analysis of Takeaways for Kucatoo-Code

Kucatoo-Code already shares some DNA with Argus: a role-based `teams` orchestrator (planner → coder → reviewer → tester → integrate, `model_harness/teams/orchestrator.py`), a confirmation-gated tool layer, a file-action write guard (`model_harness/agents/base.py:548`), repeat-call caching and loop detection, STM/MTM/LTM memory with a proposals route, per-workspace cost tracking, and a diff-driven wiki. The gaps the paper highlights are: **no explicit mission contract**, **no independent completion gate on the single-agent loops**, **no verification-gated admission of reusable state**, and **no persistence of failed routes across runs**. The recommendations below are concrete, prioritized, and mapped to existing modules so they can be implemented incrementally.

### 3.1 Add an explicit mission contract (intent / objective / constraints / verification criteria)

**Paper idea:** the contract `Kt = (ι, ot, ct, vt)` + `Xt` separates "evidence-backed refinement" from "silent intent change"; `ManagerAdmit` requires evidence + authority + provenance for any material change (§3.1).

**Current state:** a run takes a single `goal` string; modes (`model_harness/agents/modes.py`) control tool policy but not objective semantics; `ask_user` exists only in PLAN mode.

**Actionable suggestions:**
1. Introduce a `MissionContract` dataclass (standing intent, operational objective, constraints, verification criteria, open questions) populated at run start from the goal + caller metadata, and injected into the system prompt in `BaseAgent._think` (`base.py:720`).
2. Persist it in run/session state; when the agent proposes a material objective change (e.g., Reflective's `change_plan` at `reflective.py:730`), route it through a gate that requires (a) recorded evidence (tool observations), (b) user authority via the existing `question_handler`/`ask_user` plumbing (`base.py:384`), and (c) an append-only provenance record.
3. Expose `Xt` (unresolved questions) in the console UI so ambiguity is visible, not silently resolved.

**Benefit:** turns goal drift from an invisible failure into an auditable, user-approved event; matches Kucatoo's existing confirmation philosophy.

### 3.2 Add an independent completion gate (done / continue / blocked) to the single-agent loops

**Paper idea:** completion never comes from filenames, token volume, or prose — it comes from a Reviewer verdict (or explicitly allowed self-review with a passing verifier); 35 tasks were declared `blocked` rather than falsely completed (§4.3, §6.2). "Refusing to stop early and refusing to claim success are two expressions of the same gate."

**Current state:** ReAct/Reflective terminate on `FINAL_ANSWER:` or no-tool-call (`react.py:359`, `react.py:424`); the write guard only checks "a write tool succeeded" (`base.py:560`). The `teams` orchestrator has a reviewer role (`APPROVE | REQUEST_CHANGES`) but it is a separate pipeline, not a gate on normal agent runs.

**Actionable suggestions:**
1. Add an optional **post-run review pass**: after the loop terminates, a fresh-session reviewer agent (new role in `model_harness/teams/roles.py`, or a new agent class) inspects only the *artifacts and typed trace* — not the executor's chain-of-thought — and returns `done | continue | blocked` with a grounded next action. Wire it via the same `AgentFramework.create_agent` seam the orchestrator uses.
2. Extend the file-action guard into a **verification guard**: in `WRITE_TEST` mode, treat `run_tests`/`validate_*`/`run_python_script` as verifier-class tools and require verifier evidence (or a user-approved skip) before accepting `FINAL_ANSWER`.
3. Support a first-class **BLOCKED terminal state** (with an evidence boundary: what was and wasn't verified) instead of forcing a completion when the task is unverifiable or the objective underspecified.

**Benefit:** converts the +19pp-style gains Argus attributes to review (34/43 verifier recoveries, 22 strict rescues) into a mechanism Kucatoo can measure; reduces silent bad completions.

### 3.3 Adaptive review routing: risk-based self-review vs independent review

**Paper idea:** routing is adaptive, not randomized — the harder workload gets the Reviewer (466/731 tasks; 2.75× tokens, 1.80× time), and the funnel is interpretable because the routing policy is explicit (§6.2).

**Current state:** `requires_confirmation`/`read_only` tool flags (`tests/test_ported_tools.py` `EXPECTED_FLAGS`) are per-tool, not per-mission; modes are static.

**Actionable suggestions:**
1. Compute a per-mission **risk score** from existing signals: write tools invoked, `requires_confirmation` tools used, cost (from `model_harness/mesh/cost_tracker.py`), tests skipped, files outside allowed dirs. Above a threshold → mandatory independent review; below → recorded self-review.
2. Record `review_source` (self vs independent) per run, like Argus's `review_source=engineer_self_review`, and surface it in `routes_trace.py` output and eval reports (`model_harness/evals/report.py`).
3. Allow the routing policy itself to evolve (paper's "routing is Manager-committed"): store routing decisions in per-workspace state (see 3.4) and let a future run inherit them.

### 3.4 Verification-gated admission of memory, skills, and procedures (fixed-model self-evolution)

**Paper idea:** candidates enter `Ht = {Memory, Skills, Tools, Verifiers, Routing}` only after evidence checks + authorized commit; activity that doesn't survive the commit-and-reuse path is not self-evolution; entries can be revised/archived/retired when contradicted (§4.4, Table 2).

**Current state:** memory (STM/MTM/LTM) exists with a proposals route (`model_harness/web/memory_proposals.py`), but the project rules note domain adaptation and user profiles are **implemented but not wired into the prompt pipeline**; `Skills-Examples/` and `Tools-Examples/` are static seed examples (routes `routes_tool_examples.py` / `routes_skill_examples.py`).

**Actionable suggestions:**
1. Define an explicit **candidate → check → commit → reuse** lifecycle for memory entries and skills: a memory/skill becomes retrievable only when backed by run evidence (tool observations, test passes) and an authorized commit (explicit user approval, reviewer approval, or wiki write). Enforce it in `model_harness/memory/manager.py` and the skills catalog (`model_harness/skills/catalog.py`).
2. Add a **versioned skill library** with provenance (which run produced it, which evidence) and a retire/archive path when later results contradict a skill (paper: skills can become stale).
3. Wire the already-built domain adaptation and user profile code into `BaseAgent._think` **behind the verification gate**, so profiles influence prompts only after validated interaction history — closing the known "not wired" gap.
4. Mirror the existing test-enforced tool flags pattern: add tests asserting that no uncommitted candidate state can be retrieved (an `EXPECTED_FLAGS`-style contract for state admission).

**Benefit:** Kucatoo's Skills/memory become compounding rather than decorative; the 21%/15% startup→mature efficiency gains Argus observes become a measurable KPI for Kucatoo.

### 3.5 Persistent campaign state + append-only event tape (survive restarts at mission boundaries)

**Paper idea:** the campaign, not the transcript, is the long-lived object; a bounded `CHECKPOINT.md` (durable state, evidence refs, open questions, next step) plus an append-only typed trace; resumption from committed state after interruption (§4.2, §3.7).

**Current state:** resume-after-cap via `prior_messages` (`react.py:135`) reconstructs from transcript; compaction summarizes within a run; `routes_trace.py` already records traces but there's no per-workspace durable campaign file.

**Actionable suggestions:**
1. Add a per-workspace **`CHECKPOINT.md`-style campaign file** (e.g., `workspace/<ws>/state/campaign.md`) holding: standing intent, current objective, constraints, verification criteria, open questions, evidence references, next step. Have `BaseAgent` write it at mission boundaries and read it at startup.
2. Keep the append-only typed trace separate from the bounded checkpoint (paper's 118,633× compression ratio shows how different these two objects are); expose both via `routes_trace.py`.
3. Make mission assignment transactional (paper §4.2) so concurrent/duplicate runs can't double-execute: reuse the existing scheduler (`model_harness/workflow/scheduler.py`) to serialize missions against a campaign.

**Benefit:** multi-session long-horizon work (e.g., the paper's 254-mission campaigns) becomes possible; interruption recovery stops wasting the budget on reconstruction — Argus's explicit motivation (§3.1, Fig. 2).

### 3.6 Retain rejected routes as verified exclusions (cross-run dead-end log)

**Paper idea:** failed branches are retained as evidence and reused: "later missions can avoid repeating the branch and cite its failed evidence when proposing a pivot" (§4.4, §3.5); process-data dominance says dead branches belong in the compression when they change the next optimal action (§3.7).

**Current state:** the repeat-call cache (`react.py:508`) and loop detection (`react.py:542`) are *within-run* anti-stuck mechanisms — they stop repetition but learn nothing for the future.

**Actionable suggestions:**
1. Persist a **dead-end log** per workspace: (task hash, approach, failure measurement/verdict, evidence ref). On later runs of a similar goal (match on goal keywords or embedding via `model_harness/memory/embedding.py`), inject the top-k dead ends into the system prompt or retrieval context at startup.
2. Treat a certified dead end as a *positive* capability (paper: "A falsification action is productive when it certifies a dead branch") — count it in run metrics rather than only as failure.
3. When the agent pivots mid-run, require it to cite the recorded failure evidence (ties back to 3.1's provenance record).

**Benefit:** turns Kucatoo's loop detection from a stop mechanism into a learning mechanism; directly reduces repeated failed work across runs.

### 3.7 Stopping discipline: refuse underspecified objectives, enumerate the evidence boundary

**Paper idea:** expert users report a large part of Argus's value is "where it stops" — declining to continue on an underspecified objective surfaces unstated constraints (§1, §6.1); the ACE-2 certificate enumerates its own exclusions as part of the output (§6.8).

**Current state:** `parse_mode` falls back to EXPLORE for unknown modes (`modes.py:142`) — good default-safety; but WRITE modes may guess when verification criteria are missing, and final answers don't state exclusions.

**Actionable suggestions:**
1. When a goal demands verification (WRITE_TEST) but no verification criteria exist in the contract (3.1), require an `ask_user` clarification before heavy execution — extend the PLAN-only `ask_user` exposure to WRITE modes *for the clarification case only*.
2. Add a **scope/exclusions section** convention to final answers for write tasks (what was verified, what was not — mirroring the ACE-2 certificate) and surface it in the console.
3. Ensure `blocked` (3.2) is a legitimate, user-visible terminal outcome rather than an internal error state.

**Benefit:** reduces the "confidently wrong" class of completions; matches Kucatoo's existing safety-first identity (read-only fallback, confirmation gates).

### 3.8 Efficiency attribution and cost transparency (dense-intelligence density)

**Paper idea:** ρI = token rate × ηr × ηa × ηv, with direct vs auxiliary vs failed/no-op attribution (§3.3); the runtime reports where verification is spent and what it costs (2.75×/1.80× for routed work).

**Current state:** per-workspace cost tracking exists (`model_harness/mesh/cost_tracker.py`, usage routes) and token budgets exist (`base.py:1407`), but there's no per-step *function* attribution (reasoning vs action vs verification) and no failed-work accounting.

**Actionable suggestions:**
1. Tag each step's tokens as reasoning / action / verification / overhead (the reflection JSON at `reflective.py:143` already produces assessment categories — extend it with a category field) and aggregate per mission.
2. Add a per-task **density report** (tokens → useful work conversion) to eval runs (`model_harness/evals/report.py`, `trajectory.py`) and to the cost dashboard; include the failed/no-op share so "busy" runs are visibly inefficient.
3. Feed the attribution into the mesh's `least_cost` strategy (`model_harness/mesh/strategies.py`): if a model produces mostly auxiliary/no-op tokens on a task family, route elsewhere.

**Benefit:** Kucatoo gets an efficiency KPI that token counts alone hide (Argus's strict vs inclusive density differs ~5× — 5.95 vs 28.06 token-eq/s).

### 3.9 Reuse-value guard against negative transfer

**Paper idea:** `GL > 0` is required for "compounding intelligence"; `GL < 0` is negative transfer; the startup→mature comparison is observational, not causal (§3.8, §7.4, §8).

**Current state:** skills are static examples; nothing measures whether an adopted skill/memory actually helps later tasks.

**Actionable suggestions:**
1. Track observational **reuse deltas**: per task-family, tokens and active time before vs after a skill/memory admission (Argus's W1–6 vs W19–22 comparison is exactly this, minus causality).
2. Add a **retire/archive rule**: if a retained skill or memory shows negative transfer over N matched tasks (or is contradicted by new evidence), mark it stale and stop retrieving it — with the event recorded in the trace.
3. Document that such measurements are observational (task mix changes), as the paper does — don't over-claim.

**Benefit:** prevents the "garbage in, compounds out" failure mode; keeps the skill library self-cleaning.

### 3.10 Reconcile derived state with canonical state (the assurance-snapshot bug)

**Paper idea:** one paper campaign finished its canonical pipeline while the last stored assurance object stayed BLOCKED — "derived certification state can lag the canonical pipeline state"; reconciliation must happen before presenting assurance as final (§6.7, §9).

**Current state:** several Kucatoo surfaces are derived views over state: `Tools-Examples`/`Skills-Examples` registries, memory proposals vs the memory store, wiki AUTO tables (`scripts/wiki_tables.py`) vs code.

**Actionable suggestions:**
1. Add a **reconciliation check** (a test or CI job) asserting derived registries match their canonical sources: e.g., every tool with a bundled example exists in the tool registry; every memory proposal marked "admitted" exists in the retrievable store; wiki AUTO tables are up to date.
2. If a single source of truth is cheaper: make proposals *the* admission log and the store a projection of it.

**Benefit:** cheap insurance against exactly the class of stale-metadata bug Argus hit; fits Kucatoo's existing test-enforced culture.

### 3.11 Use the `teams` orchestrator for long-horizon campaigns; use `validation/` as the external verifier

**Paper idea:** bounded missions with role separation scale to 254-mission campaigns; external graders the runtime doesn't own (chip tools, chemistry validators) are the strongest evidence (§6.7–6.9).

**Current state:** `model_harness/teams/orchestrator.py` already implements planner→coder→reviewer→tester with retry budgets and escalation gates; `model_harness/validation/` already implements closed-loop Docker validation with probes and a fix engine.

**Actionable suggestions:**
1. Promote the orchestrator from a side pipeline to the **default executor for long-horizon goals** (goals that survive a single run's budget): decompose into missions, persist campaign state (3.5), resume at mission boundaries, and let the reviewer's `REQUEST_CHANGES` drive the retry loop (already implemented).
2. Treat `model_harness/validation/` probes/results as **task-native verifier evidence** in the completion gate (3.2): a mission over app code isn't `done` without a validation run when one is configured — the Kucatoo analogue of Argus's official verifier.
3. Record `blocked` + evidence boundary when validation cannot close (mirrors ACE-2's scope certificate).

**Benefit:** reuses existing code instead of greenfield; gives Kucatoo a credible long-horizon story with verifier-backed completions.

### 3.12 Priority roadmap

| Priority | Change | Effort | Payoff |
|---|---|---|---|
| P0 (quick wins) | 3.10 reconciliation checks; 3.2 blocked terminal state + review_source recording; 3.7 scope/exclusions in final answers | Small | Correctness & trust |
| P1 (core mechanism) | 3.1 mission contract; 3.2 verification guard in WRITE_TEST; 3.4 verification-gated memory/skill admission | Medium | The paper's core thesis applied |
| P2 (compounding) | 3.5 campaign state + event tape; 3.6 dead-end log; 3.9 reuse deltas & retirement | Medium | Cross-run learning |
| P3 (scale) | 3.3 adaptive review routing; 3.8 efficiency attribution; 3.11 orchestrator as long-horizon executor | Larger | Efficiency & multi-session campaigns |

### 3.13 Caveats when applying these ideas

- The paper's evidence is **observational, not causal** (explicitly stated in §5.3, §7.4, §8): no matched frozen-state replay, adaptive routing, single task order. Treat the 21%/15% figures as motivation for measurement, not guaranteed outcomes.
- Argus costs **1.41× aggregate tokens** vs Direct Copilot for +19pp on SWE-Bench Pro — review and routing have a real price; Kucatoo's confirmation-based UX should make that price visible, not hidden.
- Verification is only as sound as the verifier ("the runtime can record and revise a verifier, but that does not make the verifier correct") — Kucatoo should support verifier *revision* (the paper records 34 verifier recoveries; it also admits verifiers can be wrong).
- Argus is a research runtime with dedicated roles; Kucatoo is an interactive IDE console. The highest-value transfers are the *gates* (completion, admission, clarification) and the *records* (trace + checkpoint), not the full four-role bureaucracy — hence the phased roadmap above.

---

## 4. Source / References

**Primary source (attached PDF):**

- **Title:** *Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Verification-Guided Persistence, Pivoting, and Runtime Self-Evolution*
- **Authors:** Boxiu Li, Zimo Wen, Yijia Fan, Junxiang Lei, Sufeng Guo, Jiaao Wu, Ruize Tang, Mukai Li, Yifei Shen, et al. (Microsoft; Shanghai Jiao Tong University; Fudan University; Nanjing University; Tsinghua University; The University of Hong Kong; et al.)
- **Filename:** `Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf`
- **Identifier:** arXiv:2608.05144v1 [cs.AI], 5 Aug 2026 (Argus Technical Report, Aug 2026)
- **Location in this workspace:** `docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf` (29 pages, read in full)
- **Project links cited in the paper:** argusbot.cn · github.com/lbx154/Argus
- **Section/equation references used above** follow the paper's own numbering (§, Eq., Table, Figure, Algorithm 1, Proposition 1, Appendices A–F).

**Secondary sources consulted for the Kucatoo-Code analysis (workspace, read-only):**

- `docs/wiki/INDEX.md`, `docs/wiki/agents.md` (agent loop mechanics, modes, guards, compaction, budgets — verified 2026-08-09)
- `PROJECT_RULES.md` (agent framework, provider mesh, tool policies, wiki conventions)
- `model_harness/agents/base.py`, `model_harness/agents/react.py`, `model_harness/agents/reflective.py`, `model_harness/agents/modes.py`
- `model_harness/teams/orchestrator.py` (existing planner→coder→reviewer→tester pipeline)
- `model_harness/memory/` (STM/MTM/LTM), `model_harness/skills/`, `model_harness/mesh/`, `model_harness/evals/`, `model_harness/validation/`, `model_harness/web/routes_trace.py`

---

*This document was generated in EXPLORE mode from the attached PDF. All page/section claims about the paper were verified against the extracted text of all 29 pages.*
