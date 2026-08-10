# Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Summary & Terminology

> **Source of this document:**
> **File:** `docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf`
> **Title:** *Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Verification-Guided Persistence, Pivoting, and Runtime Self-Evolution*
> **Authors:** Boxiu Li, Zimo Wen, Yijia Fan, Junxiang Lei, Sufeng Guo, Jiaao Wu, Ruize Tang, Mukai Li, et al. (Microsoft; Shanghai Jiao Tong University; Fudan; Nanjing; Tsinghua; HKU; and others)
> **Type:** Argus Technical Report · Aug 2026 · arXiv:2608.05144v1 [cs.AI] · 5 Aug 2026 (29 pages)
> **Project links:** argusbot.cn · github.com/lbx154/Argus
> **Summary version:** v1.0 — generated from the PDF above.

---

## 1. One-Paragraph Summary

Argus ("Autonomous Research Generation and Understanding System") is a persistent, self-evolving agentic runtime for long-horizon reasoning. Its core thesis: long-horizon work should **persist** while evidence supports the current route, but **pivot** when verification exposes a failed route, hidden constraint, or misspecified objective — and every material change must be evidence-backed, role-gated, and recorded, so pivoting is distinguishable from failure. Four model-driven roles (Manager, Planner, Engineer, Reviewer) execute **bounded missions** against **durable project state**, across three planes (control, execution, records). Model weights stay fixed; self-evolution happens in persistent runtime state and control policy via **verification-gated admission** — candidate memories, skills, procedures, verifiers, routing decisions, and rejected routes become reusable only after role-owned review and task-native verifier evidence. In evaluations, Argus reaches ~78% on SWE-Bench Pro (vs. 59% for Direct Copilot at 1.41× tokens), 76.8% on AARRI-Bench, and a 28.0 pass-gap on mathematical data synthesis, while longitudinal analysis shows mature Waves using 21% fewer solve tokens and 15% less active time per task than startup Waves.

---

## 2. Detailed Summary

### 2.1 Problem Statement
- Long-horizon research is not a race to execute a fixed plan longer. Standing **intent** can stay stable while the operational **objective**, **constraints**, and **verification criteria** become more precise.
- Objective revision is externally indistinguishable from failure: a system that changes its target may have found the target misspecified, or may have failed and rationalized. Unrestricted pivoting invites **goal drift**.
- Prior systems (ReAct, SWE-agent, OpenHands, AI Scientist, CycleResearcher, AutoSci, FARS, Arbor) fix the objective and optimize execution. Argus takes the opposite position: pivoting is permitted and made safe by verification.
- Three properties fail in long-running agents and must hold for certification: **Continuity** (transcripts compacted/dropped), **Acceptance** (the worker certifies its own work), **Experience** (only final artifacts survive, so refuted routes can't be cited as evidence).

### 2.2 The Argus Design
- **Roles** (Table 1, p.9): Manager (commits objective/lifetime/route/stage; owns stage transitions), Planner (decomposes state into bounded tasks), Engineer (modifies artifacts, runs tools/experiments), Reviewer (independently inspects artifacts and execution records; issues done/continue/blocked verdicts).
- **Three planes** (p.9): control plane (anchors campaign, schedules), execution plane (performs bounded missions against real tools), records plane (immutable record, no completion decision).
- **Bounded missions over durable state** (p.10): the long-lived object is the campaign, not a provider transcript. Missions have explicit outcomes; scheduling is transactional; continuity comes from a shared `CHECKPOINT.md` (durable state, evidence refs, open questions, next step).
- **Report-level contract model** (p.5): `K_t = (ι, o_t, c_t, v_t)` — standing intent, current objective, known constraints, verification criteria; `X_t` = user-visible clarifications/priorities/unresolved questions. A material refinement is written `(X_{t+1}, K_{t+1}) = ManagerAdmit(X_t, K_t, K'_t, e_t, r_t, u_t)` — a normative operator (not one atomic API) projecting over contract revisions, persisted questions, replanning, stage/routing transitions, and append-only provenance.
- **Verification-gated fixed-model runtime self-evolution** (p.11): `H_{t+1} = U(H_t, τ_t, E_t, K_{t+1})`, `θ_{t+1} = θ_t` — persistent state `H_t = {Memory, Skills, Tools, Verifiers, Routing}` evolves; model parameters `θ` never change. Four-part update cycle: candidate produced → role checks against artifacts/evidence → authorized owner commits/revises/rejects → later mission retrieves it.
- **Stage dynamics** (p.6): legal transitions are hold / advance / rollback; progress need not be monotone. Research vertical stages: research, plan, benchmark, run, analysis, draft, review, submission.

### 2.3 Process-to-Capability Theory (Section 3)
- **Dense-intelligence task** (p.5): Invention (answer not retrievable), Long horizon (many dependent iterations), Verifiability (task-native evaluator distinguishes improvement from claims).
- **Dense-intelligence density** `ρ_I(T)` (p.6): useful intelligence per unit wall-clock time = token rate × reasoning efficiency × action efficiency × verification efficiency.
- **Process-data dominance** (p.8, Prop. 1): a typed process record `D_process ⊋ D_final`; `R_q(P) ≤ R_q(Y)` for any downstream decision problem (Blackwell-information ordering) — the process record is never worse than the final artifact.
- **Typed compression** `ψ⋆_b` (p.8): why an append-only event tape AND a bounded reviewed checkpoint coexist.
- **Reuse value** `G_L(ΔH_t)` (p.8): discounted counterfactual reuse value — "compounding intelligence" is a counterfactual claim, not rhetoric; negative transfer is `G_L < 0`.
- **Verified reusable yield** `Y_PRI(W)` (p.8): protocol-specific research value per token combining immediate gain, validity, and future reuse.
- **Review as selective error correction** (p.8): Bayes — review is a selective error-correction channel if reviewer sensitivity `α > β` (false-acceptance rate).
- **Role-resolved vertical traces** `φ(τ_t) = (m_t, p_t, x_t, r_t, ΔH_t)` (p.8–9): projections making authority constraints explicit.

### 2.4 Evaluation Results

**Seven benchmark arenas** (Tables 3–4, p.12–13):

| Benchmark | Backbone/Backend | Argus result | Comparison |
|---|---|---|---|
| SWE-Bench Pro | GPT-5.5/xhigh, Copilot | ≈78% accuracy (731 tasks) | Direct Copilot ≈59%; 1.41× aggregate tokens |
| SOL-ExecBench | GPT-5.5, Codex (B200, 101 kernels) | Global #6; 2× #1; 7 top-3 | 2 head-to-head wins over Recursive |
| nanochat B200 | GPT-5.5, Codex | 0.9636 BPB | Human best 0.9646 |
| nanochat H100 | GPT-5.5, Codex | 0.9855 BPB | Human best 0.9879 |
| nanoGPT speedrun | GPT-5.5, Codex (8×H100, N=10) | 79.77 s | Same-device human 80.18 s |
| AARRI-Bench | GPT-5.5, Codex | 63/82 (76.8%) | Paper best 68.3% |
| Math-Reasoning Data | GPT-5.5, Codex | 28.0 pass-gap | Arbor 20.83; Claude 8.33; Codex 6.25 |

- Additional in-progress runs: **MLE-Bench Lite** medal gate (9 medals: 3 gold, 3 silver, 3 bronze; external Kaggle grader) and **GLM-5.2** on Claude Code at 200K context (70.94% on SWE-Bench Pro, run in progress, no matched baseline — excluded from Table 4).

**Longitudinal SWE-Bench Pro evolution** (Fig. 3–4, p.15; Appendix A):
- 24 completed Waves (731 tasks). Startup W1–6 vs. mature W19–22: **21% fewer solve input tokens, 15% less active workflow time per task**.
- Non-monotone: W13–18 lowest tokens (1.47M, −50%) but longer active time (10.42 min); W23–24 late difficult tasks rebound (3.72M tokens, 9.01 min).

**Reviewer routing & recovery** (Fig. 3, Tables 5/11, p.14–15, 24):
- 466/731 (63.7%) invoke independent Reviewer; 265 (36.3%) use Engineer self-review.
- Reviewer outcomes: 388 accepted on first review, 43 revision requested, 35 blocked.
- After revision: 34/43 (79.1%) pass official verifier; 22/43 (51.2%) complete the strict continue→revision→done rescue loop.
- Reviewer-routed tasks consume 2.75× solve tokens and 1.80× active time (harder workload selected adaptively).

**Mathematical vertical (Erdős–Gyárfás campaign)** (p.16–17, Fig. 5):
- 18 bounded missions in the theorem-production window (Rounds 12–17); 35 missions overall (Table 7, p.17).
- Retains **one falsified route** (certified dead branch) + **six proof-backed theorem-frontier updates** (27→25 forced-blocker threshold; two bridge lemmas; Fano exclusion).
- Efficiency attribution (Table 6): Reasoning 56.0% direct / 39.1% auxiliary / 4.9% failed; Verification 55.4/35.0/9.6; Action 55.6/38.9/5.6; inclusive scores ~94–95%.

**Six paper-production campaigns** (p.17–18, Fig. 6–7):
- 640 aggregate campaign-hours, 254 bounded missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, 16 Stage rollbacks; **6/6 canonical pipelines reached submission completion** (2 AAAI-formatted 10-page, 4 ACL-formatted 10–13 pages).
- Representative campaign: 163.6 h, 7 early no-go rollbacks, pivot from positive method claim to a diagnostic negative-results audit (4,500-row matrix), 2 late submission repairs.

**ACE-2 chip vertical** (p.18–19): Argus specified the chip, wrote RTL, built verification env, drove mapped SKY130 synthesis + static timing — a W4A8 inference accelerator running Qwen2.5-0.5B end-to-end (24-layer, 2-token), certified 2026-08-04 against a fixed scope; certificate explicitly enumerates exclusions (no routed timing, power signoff, DRC/LVS, tapeout, silicon validation, FPGA).

**Materials generation vertical** (p.19–20): MOF generation — after removing a confound (integrator vs. score), Argus found the published Feynman–Kac particle steering discards exploration it pays for; **best-of-K independent trajectories beat the published method at matched compute** (K=8: 55.21% vs. 52.38% MOFChecker pass, p=0.0486). The admitted method is *simpler* than the published one it replaces.

**External adoption** (Appendix E): an optimized TileLang RWKV6 kernel merged upstream into `fla-org:main` (FLA PR #1045, commit c70f11c, 2026-07-20) after a Moonshot AI-affiliated maintainer review; H100 forward latency 0.199→0.168 ms (1.18×).

### 2.5 Contributions (C1–C7, p.3)
1. **C1** — Formulation of long-horizon research as verified pivoting over contract `K_t = (ι, o_t, c_t, v_t)` with `ManagerAdmit`.
2. **C2** — Runtime with typed, logged, role-owned contract refinement surfaces; same admission discipline gates fixed-model self-evolution.
3. **C3** — Measurement of where verification is spent and where the runtime refuses to terminate (466 Reviewer / 265 self-review; 43 withheld, 34 verifier recoveries, 22 strict rescues, 35 blocked).
4. **C4** — Six-project autonomous paper-production case study (640 campaign-hours, 254 missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, 16 Stage rollbacks).
5. **C5** — Role-resolved Agent trace of one mathematical campaign (1 falsified route + 6 accepted frontier updates).
6. **C6** — Unified capability floor across 7 arenas in native units (~78% SWE-Bench Pro vs. 59% Direct Copilot at 1.41× tokens).
7. **C7** — External adoption: TileLang RWKV6 kernel merged into `fla-org:main`.

### 2.6 Limitations (Section 8, p.22–23)
- User-guided pivots not prospectively evaluated publicly (qualitative motivation only).
- Contract refinement can still fail (goal drift reduced, not eliminated).
- Verification only as sound as its evidence boundary (verifiers can encode the wrong property).
- SWE-Bench Pro comparison is observational, Argus-only longitudinal; no matched frozen-state replay; no randomized routing.
- GLM-5.2 transfer evidence incomplete, no matched baseline.
- ACE-2 certified for demonstrated scope, not silicon.
- Metric calibration: coarse mission-purpose labels; reviewer sensitivity/false-acceptance and `G_L` require randomized/paired studies.
- Paper case study: one shared environment, overlapping calendar hours, model-generated review snapshots, no measured zero-touch rate.

---

## 3. Terminology / Dictionary of Terms

Terms are drawn from the PDF, with page references where the term is defined or used.

| Term | Definition (from the document) | Page |
|---|---|---|
| **Admissible pivot** | A change of route/objective supported by evidence of unreachability or misspecification, admitted through an explicit role boundary, and recorded for later missions. | 2 |
| **Argus** | "Autonomous Research Generation and Understanding System" — a persistent, self-evolving agentic runtime for long-horizon reasoning. | 2 |
| **Backlog** | Persisted queue of work items the Planner claims tasks from (part of runtime state input to the mission loop). | 10 |
| **Blocked verdict** | Reviewer outcome recording that the runtime cannot complete a task rather than emitting an unsupported completion. | 9, 14 |
| **Bounded mission** | A unit of campaign work that must terminate, pause, or transfer control explicitly; the campaign (not the session) persists. | 2, 5, 10 |
| **Campaign** | The long-lived, persisted project object with identity and objective; divided into bounded missions; survives restarts. | 5, 10 |
| **CHECKPOINT.md** | Shared file carrying durable state, evidence references, open questions, and next step across fresh model sessions. | 10 |
| **Compounding intelligence** | Counterfactual claim that accepted state updates reduce future task risk/resource cost; measured by `G_L > 0`. | 8 |
| **Constraints (c_t)** | Known constraints component of the working contract `K_t`. | 2, 5 |
| **Continue verdict** | Reviewer outcome requesting another implementation round (revision request). | 9, 14 |
| **Control plane** | The plane that anchors the campaign and schedules work. | 9 |
| **Dense-intelligence density (ρ_I)** | Useful intelligence per unit wall-clock time: `ρ_I(T) = 1/T ∫ Ṅ_tok(t)·η_r(t)·η_a(t)·η_v(t) dt`. | 6 |
| **Dense-intelligence task** | Task satisfying Invention, Long horizon, and Verifiability (a measurable result after sustained reasoning/tool use/verification). | 5 |
| **Done verdict** | Reviewer completion verdict (`done`); completion never comes from filenames, token volume, or prose keywords. | 9, 10 |
| **Durable project state (H_t)** | Persistent runtime state `{Memory, Skills, Tools, Verifiers, Routing}` that later missions retrieve or obey. | 7, 11 |
| **Engineer** | Role that modifies artifacts, invokes tools, and runs experiments for one round; may self-review allowed low-risk work. | 9 |
| **Engineer self-review** | Allowed recorded self-certification path (`review=skip`, `review_source=engineer_self_review`) for low-risk bounded work with a passing verifier. | 10 |
| **Execution plane** | The plane that performs one bounded mission against real tools and artifacts. | 9 |
| **External grader** | A task-native evaluator outside the role loop (e.g., official verifier, Kaggle leaderboard, MOFChecker). | 11 |
| **Goal drift** | Degradation of the objective toward whatever the executor can finish when objective revision is unconstrained. | 1 |
| **GoalContract revision** | A typed, logged revision of the operational contract (objective/constraints/verification) with author, precondition, audit trail. | 3 |
| **Manager** | Role that commits the objective, lifetime, route, and campaign stage; only the Manager changes campaign stage. | 9 |
| **ManagerAdmit** | Analytical (normative) operator `(X_{t+1}, K_{t+1}) = ManagerAdmit(X_t, K_t, K'_t, e_t, r_t, u_t)` making evidence/authority/provenance explicit; not one atomic API. | 5, 10 |
| **Material refinement** | An evidence-backed change to the operational contract; requires user/Manager authority and recording. | 2, 5 |
| **Mission trace (τ_t)** | `τ_t = {(s_{t,j}, a_{t,j}, y_{t,j}, e_{t,j}, r_{t,j})}` — states, actions, artifacts, measurements, review outcomes per round. | 5 |
| **No-go rollback** | A Manager decision rejecting a proposed route before it scales into an unsupported claim; retained as a certified dead branch. | 17, 18 |
| **Operational objective (o_t)** | Current objective component of the working contract; refinable by evidence while standing intent `ι` stays fixed. | 2, 5 |
| **Paused verdict** | Explicit mission state that transfers control/attention (mission must terminate, pause, or transfer explicitly). | 10 |
| **Planner** | Role that decomposes current research state into bounded tasks and dependencies; may propose future work but cannot certify missions. | 9 |
| **Process-data dominance** | `D_process ⊋ D_final` and `R_q(P) ≤ R_q(Y)`: the typed process record is never worse than the final artifact for downstream decisions (Prop. 1). | 8 |
| **Record plane** | The plane that stores what happened (immutable record) without deciding scientific completeness. | 9 |
| **Reviewer** | Role that independently inspects artifacts/execution records when required or requested; issues done/continue/blocked plus grounded next action. | 9 |
| **Reviewer-gated** | Narrow term: admission through the independent-Reviewer path only. | 11 |
| **Reviewer sensitivity (α) / false-acceptance rate (β)** | Bayes-rule parameters of review as selective error correction; review improves precision if `α > β`. | 8 |
| **Role-resolved vertical trace (φ(τ_t))** | Projection `(m_t, p_t, x_t, r_t, ΔH_t)` exposing Manager/Planner/Engineer/Reviewer actions per mission. | 8–9 |
| **Routing policy** | Manager-committed policy deciding where independent review is spent; adaptively routes harder tasks to the Reviewer. | 11, 14 |
| **Runtime self-evolution** | Narrow, fixed-model sense: persistent state/control policy evolves; model parameters `θ` stay fixed. | 11 |
| **Session roll** | Replacement of a provider session at a clean mission boundary without losing campaign state. | 17 |
| **Stage** | Ordered campaign phase (research → plan → benchmark → run → analysis → draft → review → submission); transitions hold/advance/rollback. | 6 |
| **Standing intent (ι)** | The stable user intent that the campaign must preserve; not silently changeable. | 2, 5 |
| **Strict Reviewer rescue** | A later `done` Reviewer verdict after an initial `continue` revision loop (22/43 = 51.2% on SWE-Bench Pro). | 13, 24 |
| **Task-native evaluator / official verifier** | Domain-specific executable check that distinguishes genuine improvement from persuasive claims. | 5, 11 |
| **Typed compression (ψ⋆_b)** | Decision-useful compression of the process record under context budget `b`, trading downstream risk vs. retrieval/validation cost. | 8 |
| **User decision state (X_t)** | User-visible clarifications, priorities, and unresolved questions; the only user-interface surface for intent. | 2, 5 |
| **Verification criteria (v_t)** | Verification criteria component of the working contract `K_t`. | 2, 5 |
| **Verification-gated (admission)** | Umbrella term: a candidate (memory/skill/procedure/verifier/routing/rejected route) is reusable only after evidence checks and an authorized owner commit. | 11 |
| **Verification-guided (control)** | The overall control policy deciding whether to persist, stop, or pivot based on verification. | 11 |
| **Verified reusable yield (Y_PRI)** | Protocol-specific research value per token combining immediate gain, validity, and reuse: `Σ p_valid·[ΔI + λ_g·G_L] / Σ N_tok`. | 8 |
| **Wave** | A completed batch of SWE-Bench Pro tasks used for longitudinal analysis (24 Waves, task-weighted windows W1–6 … W23–24). | 12–13 |
| **Working contract (K_t)** | Report-level summary `K_t = (ι, o_t, c_t, v_t)`: intent, objective, constraints, verification criteria at mission `t`. | 2, 5 |

---

### 4. Key Notation (from Appendix F, p.26)

| Symbol | Meaning |
|---|---|
| `o, y_0, f, B` | Objective, initial artifact, evaluator, resource budget |
| `K_t = (ι, o_t, c_t, v_t)` | Standing intent, objective, constraints, verification criteria |
| `X_t` | User-visible clarifications, priorities, unresolved questions |
| `K'_t, u_t` | Proposed contract, required admission authority |
| `τ_t` | Mission trajectory over one or more execution/review rounds |
| `H_t` | Persistent runtime state; `E_t` admitted results; `Q_t` task/evaluation definitions |
| `U` | Partial persistent-state update operator; `θ_t` fixed model parameters |
| `C_t` | Effective retained capability set |
| `φ(τ_t)` | Role-resolved mission trace `(m_t, p_t, x_t, r_t, ΔH_t)` |
| `ρ_I(T)` | Dense-intelligence density over horizon `T` |
| `η_r, η_a, η_v` | Reasoning, action, verification efficiency factors |
| `R_q(X)` | Minimum downstream decision risk observing `X` |
| `ψ⋆_b` | Decision-useful process compression under context budget `b` |
| `G_L(ΔH_t)` | Discounted counterfactual reuse value over `L` future tasks |
| `Y_PRI(W)` | Verified reusable process-intelligence yield per token |
| `α, β` | Reviewer sensitivity, false-acceptance rate |
| `R_tok` | Aggregate Argus-to-Direct-Copilot token ratio (≈1.41) |
