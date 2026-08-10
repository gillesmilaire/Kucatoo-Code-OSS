# Argus: A General-Purpose Agentic Runtime — Summary, Terminology & Kucatoo-Code Takeaways

> **Source of this document (the attached document):**
> **File:** `docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf` (29 pages, fully read)
> **Title:** *Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Verification-Guided Persistence, Pivoting, and Runtime Self-Evolution*
> **Type:** Argus Technical Report · Aug 2026 · arXiv:2608.05144v1 [cs.AI] · 5 Aug 2026
> **Authors:** Boxiu Li, Zimo Wen, Yijia Fan, Junxiang Lei, Sufeng Guo, Jiaao Wu, Ruize Tang, Mukai Li, Yifei Shen, Xiaoyu Chen, Wanbo Zhang, Runjing Gu, Yifei Gao, Yuheng Wu, Xuyao Huang, Zelong Zhao, Jiachen Zhang, Shibo Hu, Hangxi Guo, Yilin Chen, Yuzhe Zhang, Fan Yang, Chuan Wen, Xian Zhang†, Xuanhe Zhou, Zhijie Deng† († corresponding: zhxian@microsoft.com, zhijied@sjtu.edu.cn)
> **Affiliations:** Microsoft; Shanghai Jiao Tong University; Fudan University; Nanjing University; Tsinghua University; The University of Hong Kong; Peking University; CUHK Shenzhen; Donghua University; Independent Researcher
> **Project links:** argusbot.cn · github.com/lbx154/Argus · youtu.be/i8Qy9HCboQE
> **Summary version:** v2.0 — supersedes `…-summary-v1.md`; adds the Kucatoo-Code takeaways/analysis section (Section 5) that v1 lacked. Page references below refer to the PDF's printed page numbers.

---

## 1. One-Paragraph Summary

Argus ("Autonomous Research Generation and Understanding System") is a persistent, self-evolving agentic runtime for long-horizon reasoning. Its core thesis: long-horizon work should **persist** while evidence supports the current route, but **pivot** when verification exposes a failed route, hidden constraint, or misspecified objective — and every material change must be **evidence-backed, role-gated, and recorded**, so that pivoting is distinguishable from rationalized failure. Four model-driven roles — **Manager, Planner, Engineer, Reviewer** — execute **bounded missions** against **durable project state** across three planes (control, execution, records). Model weights stay fixed; self-evolution happens in persistent runtime state and control policy via **verification-gated admission**: candidate memories, skills, procedures, verifiers, routing decisions, and rejected routes become reusable only after role-owned review and task-native verifier evidence. In evaluations, Argus reaches ≈78% on SWE-Bench Pro (vs. 59% for Direct Copilot at 1.41× aggregate tokens), 76.8% on AARRI-Bench, and a 28.0 pass-gap on mathematical data synthesis; longitudinal analysis shows mature Waves using 21% fewer solve tokens and 15% less active time per task than startup Waves, while Reviewer intervention produced 34 verifier recoveries and 22 strict review-loop rescues.

---

## 2. Detailed Summary

### 2.1 Problem statement & core thesis (pp. 1–2)

- Long-horizon research is not a race to execute a fixed plan longer. Standing **intent** can stay stable while the operational **objective**, **constraints**, and **verification criteria** become more precise. A mathematical campaign rarely ends at the theorem it set out to prove; a software request is often underspecified until a candidate implementation exposes what was missing.
- Objective revision is externally indistinguishable from failure: a system that changes its target either discovered the target was misspecified, or failed and rationalized. Unrestricted pivoting invites **goal drift** — the objective degrades toward whatever the executor can finish. Prior systems (ReAct, SWE-agent, OpenHands, AI Scientist, CycleResearcher, AutoSci, FARS, Arbor) fix the objective and optimize execution toward it.
- Argus takes the opposite position: **pivoting should be permitted and made safe by verification**. An admissible pivot is supported by evidence of unreachability or misspecification, admitted through an explicit role boundary, and recorded so later missions inherit both the change and its justification.
- Three properties must hold for any certification, and each fails in long-running agents:
  - **Continuity** fails when a growing transcript is compacted or dropped, so the evidence that motivated a revision no longer exists when the revision is proposed.
  - **Acceptance** fails when the component that performs the work also declares it complete, so a revision is certified by the party with the strongest incentive to accept it.
  - **Experience** fails when only the final artifact survives, so refuted routes cannot later be cited as evidence that an objective is unreachable.

### 2.2 The Argus runtime design (pp. 5–11)

**Four roles** (Table 1, p. 9) divide research authority; interfaces are structured objects, not untyped prose:

| Role | Primary responsibility | Authoritative output |
|---|---|---|
| Manager | Commits the objective, lifetime, route, and campaign stage | Campaign division and stage transition (only the Manager changes stage) |
| Planner | Decomposes the research state into bounded tasks and dependencies | Task specifications, plan status, stage-checklist updates (may propose work, cannot certify missions) |
| Engineer | Modifies artifacts, invokes tools, runs experiments for one round | Execution result, artifacts, measurements, handoff, `review=skip\|required` selection |
| Reviewer | Independently inspects artifacts and execution records when required or requested | `done` / `continue` / `blocked` plus grounded next action and retained-state edits |

**Three planes** (p. 9): the **control plane** anchors the campaign and schedules work; the **execution plane** performs one bounded mission against real tools and artifacts; the **record plane** stores what happened immutably *without* deciding scientific completeness.

**Bounded missions over durable state** (pp. 5, 10): the long-lived object is the **campaign**, not a provider transcript. A campaign has a persisted identity and objective; work is divided into missions with explicit outcomes (terminate, pause, or transfer control explicitly). Mission assignment is transactional (no duplicate work under concurrency); resumption is tied to the persistent campaign identity. Engineer/Reviewer calls use **fresh provider sessions per round**; cross-session continuity comes from a shared `CHECKPOINT.md` carrying durable state, evidence references, open questions, and the next step. The Engineer updates it after execution; the Reviewer (when invoked) is its final editor for that round. Restart/upgrade behavior is therefore part of the method: after interruption, replay begins from committed campaign state, not from reconstructing the task out of a model transcript.

**Report-level contract model** (pp. 2, 5): the working task is summarized as **K_t = (ι, o_t, c_t, v_t)** — standing user intent, current operational objective, known constraints, and verification criteria at mission `t`. **X_t** is the user-visible state: clarifications, priorities, and unresolved questions. A material refinement is written

```
(X_{t+1}, K_{t+1}) = ManagerAdmit(X_t, K_t, K'_t, e_t, r_t, u_t)
```

where `K'_t` is the proposed contract, `e_t` is evidence, `r_t` the recorded admission outcome, and `u_t` the authorized operator/Manager decision. **ManagerAdmit is a normative analytical operator, not one atomic API** — it projects over GoalContract revisions, persisted operator questions, Planner replanning, Manager Stage/routing transitions, and append-only provenance. If evidence does not justify a material refinement, the contract and user-decision state carry forward unchanged.

**Stage dynamics** (p. 6): within a stage the campaign repeatedly applies the transition relation `M → P → E ⇄ R → M` (Reviewer `continue` returns work to Engineer; accepted/blocked returns control to Manager; Manager hold/rollback reopens planning). Legal stage transitions are `g_{n+1} ∈ {g_n, next(g_n)} ∪ prev(g_n)` — hold, advance, or rollback. Research-vertical stages: research → plan → benchmark → run → analysis → draft → review → submission. Progress need not be monotone.

### 2.3 Verification-gated fixed-model runtime self-evolution (pp. 7, 11)

The runtime separates the model from the state around it:

```
H_{t+1} = U(H_t, τ_t, E_t, K_{t+1})     θ_{t+1} = θ_t
H_t = {Memory, Skills, Tools, Verifiers, Routing}
```

`E_t` is the subset of results admitted from mission `t`; `θ_t` never changes — **online evolution requires no gradient update**. The update `U` is partial (many missions change only memory, some change nothing).

**Attributable ownership** (Table 2, p. 11): memory and skills use a work-versus-certification split (Engineer/Scientist produces the candidate, **Reviewer commits the retained form**); tools/procedures are system-configured; verification is Planner-owned (stage checklists) with Reviewer feedback; routing policy is **Manager-committed**; task definitions are Planner-authored and scheduler-committed.

**Terminology precision** (p. 11): *verification-guided* = the overall control policy (persist, stop, or pivot); *verification-gated* = the narrower admission condition on reusable updates; *Reviewer-gated* = only the independent-Reviewer path; *external grader* = a task-native evaluator outside the role loop. A complete update cycle: (1) trajectory produces a candidate; (2) the responsible role checks it against artifacts and task-native evidence; (3) the authorized owner commits, revises, or rejects; (4) a later mission retrieves the retained state. Activity that does not survive commit-and-reuse is not counted as self-evolution. Two knowledge surfaces carry reusable experience: **versioned skills** and a **project knowledge base** (source-linked records + synthesized pages from reviewed outcomes); both can be revised, archived, or retired when contradicted.

**Completion and review** (p. 10): all role invocations pass through a common instrumentation layer; a typed, append-only trace is the canonical timeline. Mission completion has an explicit **source**: allowed low-risk work may use Engineer self-review (`review=skip`, `review_source=engineer_self_review`, prompt restricted to low-risk bounded work with a passing verifier); otherwise a fresh Reviewer returns the structured verdict, and stage-closing/vertical-required review cannot be waived. **Completion never comes from filenames, token volume, or prose keywords.**

### 2.4 Process-to-capability theory (Section 3, pp. 5–9)

- **Dense-intelligence task** (p. 5): T1 *Invention* (answer not retrievable; must be discovered), T2 *Long horizon* (many dependent iterations over hours/days), T3 *Verifiability* (a task-native evaluator distinguishes genuine improvement from a persuasive but incorrect claim). Excludes open-ended ideation without an evaluator and fixed workflows needing time but no decisions.
- **Dense-intelligence density** (Eq. 4, p. 6): `ρ_I(T) = 1/T ∫ Ṅ_tok(t)·η_r(t)·η_a(t)·η_v(t) dt` — useful intelligence per wall-clock second. The efficiency factors (Eq. 5, p. 6) measure the fraction of tokens converted into **relevant reasoning** (deriving/revising/ruling out a named claim), **effective action** (changing an artifact/result set/explored branch), and **valid verification** (comparing a named claim with an explicit criterion). Repeated context, retries, no-ops, schema repair, and checkpoint maintenance count as overhead, not direct work.
- **Process-data dominance** (Eq. 10 + Prop. 1, pp. 7–8): a typed process record `D_process = {(s_k, a_k, e_k, r_k, ΔH_k)}` strictly contains the final artifact `D_final = {y⋆}`; for every downstream decision problem `q`, `R_q(P) ≤ R_q(Y)` (Blackwell-information ordering). Failed branches are included when they change the next optimal action.
- **Typed compression** (Eq. 12, p. 8): for a context budget `b`, the decision-useful object is `ψ⋆_b = argmin E_q[R_q(ψ(P)) + λ_c·C_read(ψ(P))]` — this explains why an append-only event tape *and* a bounded reviewed checkpoint coexist.
- **Reuse value** (Eq. 13, p. 8): `G_L(ΔH_t)` = discounted counterfactual reduction in future loss over the next `L` tasks. `G_L > 0` is "compounding intelligence"; `G_L < 0` is negative transfer. This turns "compounding" from rhetoric into a counterfactual claim: reuse must beat a frozen state on matched future tasks.
- **Verified reusable yield** (Eq. 14, p. 8): `Y_PRI(W) = Σ p_valid,t·[ΔI_t + λ_g·G_L(ΔH_t)] / Σ N_tok,t` — connects immediate research output to future reuse per token.
- **Review as selective error correction** (Eq. 15, p. 8): with proposal base rate `p`, Reviewer sensitivity `α`, and false-acceptance rate `β`, `Pr(C=1|A=1) = αp/(αp+β(1−p))`. If `α > β`, accepted state is more precise than the proposal stream.
- **Role-resolved vertical traces** (Eq. 16, pp. 8–9): `φ(τ_t) = (m_t, p_t, x_t, r_t, ΔH_t)` — Manager decision, Planner task, Engineer execution, structured completion verdict + source, durable state update. Two authority constraints are explicit: only the Manager changes campaign stage; mission completion records either allowed Engineer self-review or an independent Reviewer verdict.

### 2.5 Evaluation results

**Seven benchmark arenas, all in task-native units** (Tables 3–4, pp. 12–13):

| Arena | Backbone / Backend | Argus result | Comparison |
|---|---|---|---|
| SWE-Bench Pro (731 tasks) | GPT-5.5/xhigh via Copilot | ≈78% accuracy | Direct Copilot ≈59%; 1.41× aggregate tokens |
| SOL-ExecBench (B200, 101 kernels) | GPT-5.5 via Codex | Global #6; 2× #1; 7 top-3 | Two head-to-head wins over Recursive |
| nanochat B200 (5-min run) | GPT-5.5 via Codex | 0.9636 BPB | Human best 0.9646 |
| nanochat H100 (5-min run) | GPT-5.5 via Codex | 0.9855 BPB | Human best 0.9879 |
| nanoGPT speedrun (8×H100, N=10) | GPT-5.5 via Codex | 79.77 s | Same-device human 80.18 s |
| AARRI-Bench (82 research-intern tasks) | GPT-5.5 via Codex | 63/82 (76.8%) | Paper best 68.3% |
| Math-Reasoning Data synthesis | GPT-5.5 via Codex | 28.0 pass@4−pass@1 gap | Arbor 20.83; Claude 8.33; Codex 6.25 |

Also in progress (excluded from Table 4): **GLM-5.2 on Claude Code** at 200K context reaching 70.94% on SWE-Bench Pro — evidence the runtime carries its contract/routing/Reviewer policy onto a different model and surface without re-instrumentation (p. 13); **MLE-Bench Lite** under a reviewer-approved medal gate — 9 medals (3 gold, 3 silver, 3 bronze) awarded by the external Kaggle grader, including a verification-gated route change on transparent-conductors after the grader rejected the first approach (Table 5, p. 14).

**Longitudinal self-evolution (SWE-Bench Pro, 731 tasks, 24 completed Waves)** (Fig. 4, p. 15; Appendix A, p. 24):

- Mature operation (W19–22) uses **21% fewer solve input tokens** and **15% less active workflow time** per task than startup (W1–6). W13–18 reaches a 50% token reduction but longer active time — tokens and latency do not move together. W23–24 (late difficult tasks) rebounds in both metrics.
- The comparison is **observational**, not a controlled frozen-state replay: task identity, repo mix, difficulty, and retained state all vary across Waves (limitation acknowledged at p. 13).

**Reviewer routing and recovery** (Fig. 3, p. 15; Table 11, p. 24):

- 466/731 (63.7%) tasks invoked an independent Reviewer; 265 (36.3%) used Engineer self-review.
- Reviewer outcomes: 388 accepted on first review; **43 revision requested** (`continue`); **35 blocked** (recorded as not completable rather than falsely completed).
- After revision: **34/43 (79.1%) passed the official verifier**; **22/43 (51.2%) completed the strict continue→revision→done rescue loop**.
- Reviewer-routed tasks consumed 2.75× solve tokens and 1.80× active time — the routing policy adaptively selects a harder workload.

**Mathematical vertical (Erdős–Gyárfás campaign)** (Fig. 5, p. 16; Table 6, p. 17): the campaign retains **one falsified route** (a certified dead branch — a 24-vertex witness disproving a proposed reduction) alongside **six proof-backed theorem-frontier updates** (including a 27→25 forced-blocker threshold strengthening and two bridge lemmas). Efficiency attribution: Reasoning 56.0% direct / 39.1% auxiliary / 4.9% failed; Verification 55.4/35.0/9.6; Action 55.6/38.9/5.6 (inclusive scores ~94–95%).

**Six paper-production campaigns** (Fig. 6, p. 17; Fig. 7, p. 18): 640 aggregate campaign-hours, 254 bounded missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, **16 Stage rollbacks**, 6/6 canonical pipelines to submission (2 AAAI-formatted 10-page, 4 ACL-formatted 10–13 pages). The representative campaign uses **7 no-go rollbacks** to reframe a failed method search as a 4,500-row negative-results study, then repairs two late submission defects without resetting research state. A consistency failure is also reported: one pipeline's final PDF completed while its last stored assurance snapshot stayed BLOCKED — derived certification state can lag canonical pipeline state (p. 18).

**ACE-2 chip vertical** (pp. 18–19): Argus specified the chip, wrote RTL, built the verification environment, and drove mapped SKY130HD synthesis + OpenSTA static timing — a W4A8 inference accelerator running Qwen2.5-0.5B end-to-end (24 layers, 2 tokens; 13,914/13,914 commands over ~1.24B simulator cycles; 62,283 cells, 0.614 mm², +0.6966 ns setup slack). The certificate enumerates its own exclusions (no routed timing, power signoff, DRC/LVS, tapeout, silicon, FPGA) — the scope conditions are part of the output.

**Materials-generation vertical (MOF)** (pp. 19–20): after removing a confound (published Feynman–Kac steering switches the integrator from ODE to SDE; the integrator change alone is insignificant at p=0.238), Argus found the steering discards exploration it paid for: **best-of-K independent trajectories beat the published method at matched compute** (K=8: 55.21% vs 52.38% MOFChecker pass, p=0.0486), and the admitted method is *simpler* than the one it replaces. The campaign also records where it stops (no independent holdout, no end-to-end system, no relaxation/DFT checks) rather than declaring a release.

**External adoption** (Appendix E, p. 26): an Argus-optimized TileLang RWKV6 kernel was reviewed by a Moonshot AI-affiliated FLA maintainer and merged into `fla-org:main` (PR #1045, commit c70f11c; H100 forward latency 0.199→0.168 ms, 1.18×).

### 2.6 Contributions (C1–C7, p. 3)

1. **C1** — Long-horizon research as verified pivoting over contract `K_t = (ι, o_t, c_t, v_t)` with the analytical `ManagerAdmit` operator.
2. **C2** — Typed, logged, role-owned contract-refinement surfaces; the same admission discipline gates fixed-model runtime self-evolution.
3. **C3** — Measurement of where verification is spent and where the runtime refuses to terminate (466/265 routing; 43 withheld; 34 verifier recoveries; 22 strict rescues; 35 blocked).
4. **C4** — Six-project autonomous paper-production case study (640 hours, 254 missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, 16 rollbacks).
5. **C5** — Role-resolved Agent trace of a mathematical campaign (1 falsified route + 6 accepted frontier updates).
6. **C6** — Capability floor across 7 arenas in native units — verification machinery does not cost end-task performance.
7. **C7** — External adoption of an Argus-produced artifact (RWKV6 kernel merged into FLA).

### 2.7 Limitations (Section 8, pp. 22–23)

- User-guided pivots are not prospectively evaluated (internal cases are qualitative motivation only).
- Contract refinement can still fail: goal drift is reduced, not eliminated; Manager/operator can approve poorly framed tradeoffs; recorded intent can omit tacit requirements; `K_t`/`X_t` is distributed across surfaces, not one atomic transaction.
- Verification is only as sound as its evidence boundary — a verifier can encode the wrong property.
- SWE-Bench Pro comparison is whole-system and observational; no matched frozen-state replay, randomized task order, or randomized review routing; per-Wave Direct-Copilot token/time records unavailable.
- ACE-2 is certified for a demonstrated scope, not silicon; the materials numbers are not an independent holdout and share the same validator the selection optimizes against (a verifier-shaped-objective risk the report itself names).
- Metric calibration: coarse mission-purpose labels; `α/β` and `G_L` need randomized/paired studies; the runtime-to-model training path (SFT/RL from retained trajectories) is a hypothesis, not a result.
- Paper case study: one shared environment, overlapping calendar hours, model-generated review snapshots, no measured zero-touch rate.

---

## 3. Terminology / Dictionary of Terms

Terms drawn from the PDF; page = printed page of the attached document.

| Term | Definition (from the document) | Page |
|---|---|---|
| **Acceptance (property)** | Certification fails when the component that performs the work also declares it complete — the party with the strongest incentive to accept it certifies the revision. | 2 |
| **Admissible pivot** | A change of route/objective supported by evidence of unreachability or misspecification, admitted through an explicit role boundary, and recorded so later missions inherit the change and its justification. | 2 |
| **Argus** | "Autonomous Research Generation and Understanding System" — the persistent, self-evolving, general-purpose agentic runtime presented in the report. | 2 |
| **Backlog** | Persisted queue of work items the Planner claims bounded tasks from (part of runtime state input to the mission loop). | 10 |
| **Blocked verdict** | Reviewer outcome recording that the runtime cannot complete a task, instead of emitting an unsupported completion. | 9, 14 |
| **Bounded mission** | A unit of campaign work that must terminate, pause, or transfer control explicitly; continuity belongs to the persistent campaign, not an unbounded model session. | 2, 5, 10 |
| **Campaign** | The long-lived, persisted project object with identity and objective; divided into bounded missions; survives restarts and session rolls. | 5, 10 |
| **Capability floor** | The claim that verification machinery does not cost end-task performance — one runtime reaches competitive outcomes across seven arenas in native units. | 13, 21 |
| **CHECKPOINT.md** | Shared file carrying durable state, evidence references, open questions, and the next step across fresh provider sessions; final editor per round is the Reviewer when invoked. | 10 |
| **Compounding intelligence** | Counterfactual claim that an admitted state update reduces future task risk/resource cost; measured by reuse value `G_L > 0`. | 8 |
| **Constraints (c_t)** | Known-constraints component of the working contract `K_t`. | 2, 5 |
| **Continue verdict** | Reviewer outcome requesting another implementation round (a revision request). | 9, 14 |
| **Continuity (property)** | Certification fails when a growing transcript is compacted or dropped, so the evidence motivating a revision no longer exists when the revision is proposed. | 2 |
| **Control plane** | The plane that anchors the campaign and schedules work (control owns scheduling, no scientific verdict). | 9 |
| **Dense-intelligence density (ρ_I)** | Useful intelligence per unit wall-clock time: `ρ_I(T) = 1/T ∫ Ṅ_tok(t)·η_r(t)·η_a(t)·η_v(t) dt`. | 6 |
| **Dense-intelligence task** | Task satisfying Invention (T1), Long horizon (T2), and Verifiability (T3) — sustained reasoning/tool use/verification to a measurable result. | 5 |
| **Done verdict** | Reviewer completion verdict; completion never comes from filenames, token volume, or prose keywords. | 9, 10 |
| **Durable project state (H_t)** | Persistent runtime state `{Memory, Skills, Tools, Verifiers, Routing}` that later missions retrieve or obey. | 7, 11 |
| **Engineer** | Role that modifies artifacts, invokes tools, and runs experiments for one round; may self-review allowed low-risk bounded work (`review=skip`). | 9 |
| **Engineer self-review** | Recorded self-certification path (`review_source=engineer_self_review`) restricted to low-risk bounded work with a passing verifier; never allowed where vertical/stage-closing policy requires independence. | 10 |
| **Execution plane** | The plane that performs one bounded mission against real tools and artifacts. | 9 |
| **Experience (property)** | Certification fails when only the final artifact survives, so refuted routes cannot later be cited as evidence an objective is unreachable. | 2 |
| **External grader** | A task-native evaluator outside the role loop (official verifier, Kaggle leaderboard, MOFChecker, static-timing engine). | 11 |
| **Goal drift** | Degradation of the objective toward whatever the executor happens to be able to finish, when objective revision is unconstrained. | 1 |
| **GoalContract revision** | A typed, logged revision of the operational contract (objective/constraints/verification) with an author, precondition, and audit trail. | 3 |
| **Manager** | Role that commits the objective, lifetime, route, and campaign stage; only the Manager changes campaign stage. | 9 |
| **ManagerAdmit** | Normative analytical operator `(X_{t+1}, K_{t+1}) = ManagerAdmit(X_t, K_t, K'_t, e_t, r_t, u_t)` making evidence/authority/provenance explicit; a projection over runtime surfaces, not one atomic API. | 5, 10 |
| **Material refinement** | An evidence-backed change to the operational contract; requires recorded evidence, a verdict, and authorized user/Manager authority. | 2, 5 |
| **Mission trace (τ_t)** | `τ_t = {(s_{t,j}, a_{t,j}, y_{t,j}, e_{t,j}, r_{t,j})}` — per-round states, actions, artifact states, measurements, and review/admission outcomes. | 5 |
| **No-go rollback** | Manager decision rejecting a proposed route before it scales into an unsupported claim; the route is retained as a certified dead branch. | 17, 18 |
| **Operational objective (o_t)** | Current-objective component of the working contract; refinable by evidence while standing intent `ι` stays fixed. | 2, 5 |
| **Paused verdict** | Explicit mission state that transfers control/attention (missions must terminate, pause, or transfer explicitly). | 10 |
| **Planner** | Role that decomposes the current research state into bounded tasks and dependencies; may propose future work but cannot certify missions. | 9 |
| **Process-data dominance** | `D_process ⊋ D_final` and `R_q(P) ≤ R_q(Y)` for every downstream decision problem (Prop. 1) — the typed process record is never worse than the final artifact (Blackwell-information ordering). | 7–8 |
| **Record plane** | The plane that stores what happened (immutable record) without deciding scientific completeness. | 9 |
| **Rejected branch / certified dead branch** | A falsified route retained (with its witness/evidence) so later missions can avoid repeating it and cite it when proposing a pivot. | 6, 16 |
| **Reviewer** | Role that independently inspects artifacts and execution records when required or requested; issues `done`/`continue`/`blocked` plus a grounded next action. | 9 |
| **Reviewer-gated** | Narrow admission term: through the independent-Reviewer path only (as opposed to the umbrella verification-gated). | 11 |
| **Reviewer sensitivity (α) / false-acceptance rate (β)** | Bayes-rule parameters of review as a selective error-correction channel; accepted state is more precise than the proposal stream when `α > β`. | 8 |
| **Role-resolved vertical trace (φ(τ_t))** | Projection `(m_t, p_t, x_t, r_t, ΔH_t)` exposing Manager/Planner/Engineer/Reviewer actions and the durable update per mission. | 8–9 |
| **Routing policy** | Manager-committed policy deciding where independent review is spent; observed routing concentrates review on harder, more resource-intensive tasks. | 11, 14 |
| **Runtime self-evolution** | Narrow, fixed-model sense: persistent state and control policy evolve; model parameters `θ` stay fixed. | 11 |
| **Session roll** | Replacement of a provider session at a clean mission boundary without losing campaign state. | 17 |
| **Stage** | Ordered campaign phase (research → plan → benchmark → run → analysis → draft → review → submission); legal transitions hold/advance/rollback. | 6 |
| **Standing intent (ι)** | The stable user intent a campaign must preserve; not silently changeable. | 2, 5 |
| **Strict Reviewer rescue** | A later `done` Reviewer verdict after an initial `continue` revision loop (22/43 = 51.2% on SWE-Bench Pro). | 13, 24 |
| **Task-native evaluator / official verifier** | Domain-specific executable check distinguishing genuine improvement from persuasive but incorrect claims. | 5, 11 |
| **Token conversion / efficiency attribution** | Splitting tokens into direct (frontier-changing), auxiliary (coordination/state maintenance), and failed/no-op shares (≈56%/39%/5% in the mathematical case). | 16–17 |
| **Typed compression (ψ⋆_b)** | Decision-useful compression of the process record under context budget `b`, trading downstream risk against retrieval/validation cost; why event tape and bounded checkpoint coexist. | 8 |
| **User decision state (X_t)** | User-visible clarifications, priorities, and unresolved questions — the user-interface surface for intent. | 2, 5 |
| **Verification criteria (v_t)** | Verification-criteria component of the working contract `K_t`. | 2, 5 |
| **Verification-gated (admission)** | Umbrella term: a candidate (memory/skill/procedure/verifier/routing/rejected route) is reusable only after evidence checks and an authorized-owner commit. | 11 |
| **Verification-guided (control)** | The overall control policy deciding whether to persist, stop, or pivot based on verification. | 11 |
| **Verified reusable yield (Y_PRI)** | Protocol-specific research value per token combining immediate gain, validity, and future reuse: `Σ p_valid,t·[ΔI_t + λ_g·G_L(ΔH_t)] / Σ N_tok,t`. | 8 |
| **Wave** | A completed batch of SWE-Bench Pro tasks used for longitudinal analysis (24 Waves; task-weighted windows W1–6 startup … W23–24 late difficult tasks). | 12–13 |
| **Working contract (K_t)** | Report-level summary `K_t = (ι, o_t, c_t, v_t)`: intent, objective, constraints, verification criteria at mission `t`. | 2, 5 |
| **Zero-touch rate** | Fraction of rounds run unattended between operator-owned escalation points; acknowledged as not measured publicly. | 2, 23 |

---

## 4. Key Notation (from Appendix F, p. 26)

| Symbol | Meaning |
|---|---|
| `o, y_0, f, B` | Objective, initial artifact, evaluator, resource budget |
| `K_t = (ι, o_t, c_t, v_t)` | Standing intent, objective, constraints, verification criteria |
| `X_t` | User-visible clarifications, priorities, unresolved questions |
| `K'_t, u_t` | Proposed contract, required admission authority |
| `τ_t` | Mission trajectory over one or more execution/review rounds |
| `Γ_t` | Round-level operational records before trajectory projection |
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
| `V_R(T)` | Accumulated research value over horizon `T` |
| `R_tok` | Aggregate Argus-to-Direct-Copilot token ratio (≈1.41) |

---

## 5. Takeaways for Kucatoo-Code

> Scope note: this section maps Argus mechanisms to Kucatoo-Code as it exists today (verified 2026-08-09 against `docs/wiki/` and `model_harness/`). File references are to the current code. Each takeaway states: **what Argus does → where Kucatoo stands → concrete change → touchpoints**. Priorities are consolidated in §5.4.

### 5.1 What Kucatoo-Code already has (alignment map)

Kucatoo-Code is closer to Argus than a naive agent loop. Several Argus mechanisms already exist in some form:

| Argus mechanism | Kucatoo counterpart | Notes |
|---|---|---|
| Bounded missions / budgets | `max_steps`, `max_token_budget`, `max_time_sec` with `_offer_continue` gate (`agents/base.py:384`, `agents/react.py:202`) | Already "mission-like": caps + explicit pause for user continuation |
| Operator escalation points | `ask_user` tool + `question_handler` + confirmation gates (`agents/base.py:662`, `base.py:1283`; `tools/builtin.py:158`) | Material-choice policy is already Argus-like |
| Progress classification / no-op detection | Exact-repeat call cache + loop detection after 3 repetitions (`agents/react.py:508`, `react.py:542`) | Covers repeated *calls*, not repeated *non-progress* |
| Typed compression under context budget | Summary-based compaction with deterministic digest fallback (`agents/compaction.py:33,122`; `agents/base.py:1014`) | Matches Argus's `ψ⋆_b` idea; differs on what is kept |
| Fail-open reliability | Memory/workflow/SkillDAG all fail-open (`memory/manager.py:211`, `skilldag/client.py:40`) | Strong alignment with Argus's pragmatic stance |
| Role separation (Manager/Planner/Engineer/Reviewer) | `model_harness/teams/` — `TeamOrchestrator` with planner → coder → reviewer → tester presets (`teams/orchestrator.py:224`, `teams/presets.py`) | **The single biggest existing asset to build on** (see 5.3.1) |
| Adaptive routing | Provider mesh strategies incl. `capability_match`, `a_b_test`, `weighted` (`mesh/mesh.py:129-139`) | Routing is model-level; Argus adds *verification*-level routing |
| Persistent memory tiers | STM/MTM/LTM + embeddings (`memory/manager.py:41`, `memory/mtm.py:38`, `memory/ltm.py:51`) | Write path is un-gated today (see 5.3.3) |
| Reusable skills | SkillDAG sidecar search/enrich + mining (`skilldag/integration.py:59,151`) | Mining is un-gated today (see 5.3.3) |
| Fixed-model self-evolution | No training loop; evolution = memory + skills + config | Already fixed-model by construction |

### 5.2 The three headline gaps

1. **No contract object.** Kucatoo runs on a single `goal` string. Argus's central abstraction — separating standing intent `ι` from operational objective `o_t`, constraints `c_t`, verification criteria `v_t`, and user-decision state `X_t` — has no counterpart. Consequently there is no way to *record* an objective revision, and no authority gate on one. The Reflective agent's `change_plan` / `revised_approach` path (`agents/reflective.py:730`) lets the same model that did the work re-scope the work — precisely Argus's **Acceptance** failure mode.
2. **No verification-gated admission of reusable state.** Memory promotion is heuristic (`importance ≥ 0.7` → LTM, `memory/manager.py:57`), `MemoryAwareAgent` auto-stores each task+result (`memory/memory_agent.py:87`), and SkillDAG mining fires on every completed exchange (`skilldag/integration.py:151`) — all without an evidence check or an authorized owner commit. Argus's whole point is that a candidate is *not* reusable merely because a role produced it.
3. **Completion verdicts are not evidence-typed.** Kucatoo terminates on `FINAL_ANSWER:`/no-tool-call (subject to the file-action guard, `agents/react.py:359,424`) or on the Reflective model's self-declared `complete` (`agents/reflective.py:759`). There is no `blocked` verdict (guards' `GuardVerdict.blocked`, `guards/pipeline.py:46`, is content moderation, not "cannot complete"), and no recorded `review_source` proving which authority certified completion.

### 5.3 Recommended changes (grouped, concrete)

#### 5.3.1 Role separation & review: finish the "Acceptance" fix that `teams/` started

**What Argus does:** four roles with explicit authority; mission completion has a recorded source — allowed Engineer self-review for low-risk work, mandatory independent Reviewer for stage-closing/high-risk work; Reviewer verdicts `done | continue | blocked` with a grounded next action; routing adaptively concentrates review on harder tasks.

**Where Kucatoo stands:** `model_harness/teams/` already implements planner → coder → reviewer → tester with retry-with-feedback and a human escalation gate (`teams/orchestrator.py`, `teams/presets.py`: `feature-team`, `review-pair`, `max_retries=2`, `gated_stages=["plan"]`). It is thin by design and appears to be a library seam (not obviously wired into the main web query path). The single-agent paths (`ReActAgent`, `ReflectiveAgent`) still self-certify.

**Concrete changes:**
1. **Wire the teams pipeline into the agent run path** for WRITE_TEST-style goals (or add an optional `review` pass to the single-agent loop): after the Engineer finishes, run a fresh Reviewer agent (new provider session, EXPLORE mode — already the role default per `teams/roles.py`) that inspects the *artifacts and execution record*, returning a structured verdict. Record `review_source = engineer_self_review | reviewer` on the step/state.
2. **Add the `blocked` verdict** to the Reviewer output contract (`teams/orchestrator.py:173` already parses reviewer JSON): a `blocked` outcome ends the mission with evidence ("cannot complete: …") instead of forcing a final answer or an untyped FAIL. The report's 35 honest `blocked` tasks are a feature, not a bug.
3. **Add a `hold`/`rollback` transition** to `TeamState`: today the state machine is a forward pipeline with terminal COMPLETED/FAILED/ESCALATED; Argus's stage dynamics (`g_{n+1} ∈ {g_n, next, prev}`) allow returning to an earlier stage with retained state — this is what produced the 16 Stage rollbacks that *repaired* the six papers.
4. **Give the Reviewer the artifacts, not the summary** (Argus: "review of the actual outputs and execution record rather than only the Engineer's summary"). Pass `StageRecord`/tool outputs + diff, not just the handoff text.

**Touchpoints:** `model_harness/teams/orchestrator.py`, `teams/presets.py`, `teams/roles.py`, `teams/gates.py`; agent loop `agents/base.py`, `agents/react.py`, `agents/reflective.py`; web wiring `model_harness/web/routes_query.py` (agent stream).

#### 5.3.2 Contract model & governance: separate intent from objective; gate material revisions

**What Argus does:** `K_t = (ι, o_t, c_t, v_t)` + `X_t`; material refinement requires evidence `e_t`, recorded outcome `r_t`, and authorized authority `u_t` (`ManagerAdmit`). Users report its practical value is *where it stops*: refusing to continue on an underspecified objective surfaces constraints the user hadn't stated.

**Where Kucatoo stands:** one `goal` string; `ask_user` is limited to "material and hard to reverse" choices, at most one per run (`tools/builtin.py:158`); steering arrives as ad-hoc `[STEER FROM USER]` messages (`agents/base.py:481`); the Reflective `change_plan` is self-granted.

**Concrete changes:**
1. Introduce a lightweight **MissionContract** dataclass on the run state: `intent` (immutable, from the user goal), `objective` (current operational target), `constraints` (from goal/context), `verification_criteria` (how success will be judged), `open_questions` (the `X_t` analogue). Seed it at run start; persist it in `state`.
2. **Role-gate objective revision:** if the agent's own reasoning proposes changing the *objective* (not just the plan), route through `ask_user` with the evidence — do not let the working model self-approve. Plan changes stay autonomous; objective changes become operator-owned escalation points. This is the single highest-value governance change from the paper.
3. **Refuse on underspecified objectives:** when a goal lacks verifiable criteria, Argus's observed behavior is to stop and surface the missing constraint. Map this to Kucatoo's `ask_user`/PLAN mode: instead of guessing, ask "how will success be verified?" for WRITE_TEST goals without tests. Keep the "state the default and proceed" rule for everything else so productivity isn't lost.

**Touchpoints:** `agents/base.py` (run state, `_drain_pending_instructions`, ask_user plumbing), `agents/modes.py`, `tools/builtin.py` (ask_user policy text), `web/routes_query.py`.

#### 5.3.3 Verification-gated admission: make memory/skills "reusable only after evidence + authorized commit"

**What Argus does:** candidates (memories, skills, procedures, verifiers, routing decisions, rejected routes) enter `H_t` only via a four-step cycle: produce → check against artifacts/task-native evidence → authorized owner commits/revises/rejects → later mission retrieves. Failed branches are retained as *certified dead branches* that later missions can cite. Ownership is explicit (Table 2, p. 11).

**Where Kucatoo stands:** LTM promotion is `importance ≥ 0.7` (no evidence link); `MemoryAwareAgent` auto-stores every run with a heuristic score; SkillDAG mining is fire-and-forget on every completed exchange; the client never calls the sidecar's propose-before-commit endpoints (verified in the wiki: "The Kucatoo-Code client does not call these — it only searches and mines").

**Concrete changes:**
1. **Evidence-linked admission for LTM:** before a candidate reaches LTM (importance ≥ 0.7 or access-count promotion), require (a) a source reference (run id / trajectory / artifact path) and (b) either a passing task-native check (tests passed in WRITE_TEST) or explicit user/reviewer confirmation. Store the justification with the item; later recall can surface it.
2. **Gate SkillDAG mining:** only mine skills from runs that (a) reached a genuine completion and (b) passed their verifier where one exists; tag each mined skill with its provenance. Optionally call the sidecar's `propose` endpoints first (they exist server-side; the client just doesn't use them).
3. **Retain certified dead branches:** when a run ends FAILED/blocked or a route is falsified, persist a structured "dead branch" record (goal, approach, witness/evidence, verdict). Expose it to later runs (e.g., in the `=== Relevant memory ===` block or a dedicated knowledge surface) so Kucatoo avoids repeating dead ends — Argus's *Experience* property.
4. **Give each component an owner:** mirror Table 2 — memory/skills = Engineer-produces/Reviewer-commits; routing = user/manager-committed; tools = system-configured. Even a light ownership tag on memory/skill records would force the admission discipline.

**Touchpoints:** `memory/manager.py`, `memory/memory_agent.py`, `memory/ltm.py`, `skilldag/integration.py`, `skilldag/client.py`; recall injection `agents/base.py:1073`, `web/routes_query.py:658`.

#### 5.3.4 Persistent campaign state & bounded missions: survive compaction and restarts

**What Argus does:** the campaign (not the transcript) is the long-lived object; missions are transactional at clean boundaries; continuity comes from `CHECKPOINT.md` + an append-only typed event trace + a bounded reviewed checkpoint (the tape/checkpoint duality of Eq. 12); sessions are rolled at mission boundaries with fresh provider sessions.

**Where Kucatoo stands:** resume-after-cap exists via `prior_messages` + `[CONTINUING AFTER A CAP]` (`agents/react.py:135`) — but resume reconstructs from the transcript; compaction summarizes away the middle of the conversation, which can destroy the *evidence* that motivated a change (Argus's **Continuity** failure mode); there is no persistent checkpoint file; no typed append-only event trace.

**Concrete changes:**
1. **Persist a per-run checkpoint** (`CHECKPOINT.md`-style: goal, contract, evidence refs, open questions, next step, verdicts) at mission boundaries in the workspace/run dir; on resume, load the checkpoint into the system prompt instead of (or in addition to) replaying messages.
2. **Write an append-only typed event log** per run (state → action → artifact → measurement → verdict), kept *outside* the compaction pipeline, so evidence survives context compression. Compaction becomes a projection over the log rather than the only memory of what happened.
3. **Transactional mission boundaries:** only commit durable state (memory/skills/checkpoint) at clean boundaries — after a verdict, not mid-loop — and record each mission's outcome (`done | blocked | paused | failed`) with its `review_source`.

**Touchpoints:** `agents/base.py` (`_maybe_compact_messages`, resume), `agents/compaction.py`, `agents/react.py:135`, new `model_harness/campaign/` module (or `data/` layout), `web/routes_query.py`.

#### 5.3.5 Process data & efficiency metrics: measure token conversion, not just spend

**What Argus does:** `ρ_I` density with `η_r / η_a / η_v` attribution (direct vs auxiliary vs failed); longitudinal windows (startup vs mature: −21% tokens, −15% time); `G_L` reuse value; trajectory-level analysis in native units.

**Where Kucatoo stands:** cost tracking exists per session/model (`mesh/cost_tracker.py:25`), and `StageRecord` already records `tokens`, `cost_usd`, `duration_ms` per team stage; but there is no classification of *what* the tokens did, and eval runs (`eval_results/ab_on_*.json` etc.) are endpoint-level A/B without trajectory-level resource accounting.

**Concrete changes:**
1. **Classify steps into reasoning / action / verification** in the agent loop (steps are already typed: THINK, ACT, OBSERVE, REFLECT, tool calls, and test runs in WRITE_TEST) and compute per-run direct/auxiliary/failed shares like Argus Table 6. Surface "token conversion" in the console next to raw cost.
2. **Add a `G_L`-style reuse measurement:** track solve tokens/time per task *window* across a workspace's history and report whether retained memory/skills reduce cost over time (Argus's startup-vs-mature analysis is directly reproducible with Kucatoo's per-workspace data).
3. **Keep trajectory data for future training:** persist typed trajectories (states, tool actions, measurements, verdicts, state updates — *not* raw chain-of-thought) so the process data can later feed SFT/RL, exactly as Argus intends.

**Touchpoints:** `agents/base.py` (step records), `mesh/cost_tracker.py`, `teams/orchestrator.py` (`StageRecord`), `run_evals.py`, console/web UI.

#### 5.3.6 Routing & cost: verification-aware routing and persisted routing decisions

**What Argus does:** routing policy is a Manager-committed component of `H_t`; observed routing sent 63.7% of tasks to the Reviewer at 2.75× tokens/1.80× time — adaptive, risk-based verification spend.

**Where Kucatoo stands:** the mesh routes by model-level strategies (`first_available`, `round_robin`, `least_cost`, `least_latency`, `capability_match`, `weighted`, `a_b_test` — `mesh/mesh.py:129-139`) with circuit breakers and budgets; there is no verification-level dimension (e.g., when to invoke independent review, when to demand a verifier).

**Concrete changes:**
1. **Add a verification-routing policy** (task risk → reviewer required / self-review allowed / must run tests) as a persisted, user-committable setting — the "Routing" slot in `H_t`.
2. **Persist routing decisions** (which model + which review path a task got, and why) so later tasks and the cost tracker can learn from them; `a_b_test` already exists for controlled experiments — keep it and add trajectory-level metrics to its eval harness.

**Touchpoints:** `mesh/mesh.py`, `mesh/dtos.py` (`MeshConfig`), `core/config.py`, `web/routes_query.py`.

#### 5.3.7 Product & operational lessons

1. **"Where it stops" is a feature.** Argus users value the runtime *declining* to continue on an underspecified objective. Kucatoo's PLAN/EXPLORE modes and `ask_user` already support this; make refusal-with-evidence a first-class outcome (a `blocked`-style mission outcome with the surfaced constraint) rather than a failure.
2. **Reconcile derived state with canonical state.** Argus recorded a case where the final PDF completed but the last assurance snapshot stayed BLOCKED — "derived certification state can lag the canonical pipeline state." Kucatoo has analogous derived state (memory importance scores, SkillDAG graph, wiki `.wiki-state.json`, eval results); before presenting any derived summary as authoritative, reconcile it against the canonical run state.
3. **Audit trail for state changes.** Every material change should have an author, a precondition, and a recorded justification (Argus's GoalContract revisions). The wiki already tracks `sources:` and `verified_at` per page; extend the same discipline to memory/skill/routing changes so later missions inherit the *justification*, not just the change.
4. **The training interface.** Argus's retained trajectories are explicitly a corpus for future SFT/RL (AgentInstruct/Agent-FLAN/Agent Lightning are cited). Kucatoo's logs + future typed event logs position it to do the same without a training loop today — collect the data now, train later.

### 5.4 Prioritized action list

| Priority | Action | Argus basis | Primary touchpoints |
|---|---|---|---|
| **P0** | Add `blocked` verdict + `review_source` recording to completion paths (single agents and teams) | §4.3; C3 (35 blocked; 34 verifier recoveries) | `agents/base.py`, `agents/react.py`, `agents/reflective.py`, `teams/orchestrator.py` |
| **P0** | Introduce MissionContract (intent/objective/constraints/verification/open questions) and role-gate objective revisions via `ask_user` | §3.1; `ManagerAdmit`; §7.3 | `agents/base.py`, `tools/builtin.py`, `web/routes_query.py` |
| **P0** | Evidence-gate LTM promotion + SkillDAG mining (provenance, passing-verifier-or-user-confirm) | §4.4; Table 2 | `memory/manager.py`, `memory/memory_agent.py`, `skilldag/integration.py` |
| **P1** | Wire teams pipeline (planner→coder→reviewer→tester) into WRITE_TEST runs; Reviewer inspects artifacts, not summaries | §4.1–4.3; §7.2 | `teams/orchestrator.py`, `web/routes_query.py`, `factory.py` |
| **P1** | Persist per-run checkpoint + append-only typed event log outside compaction; transactional mission boundaries | §4.2; Eq. 12 (tape vs checkpoint) | `agents/base.py`, `agents/compaction.py`, new `campaign/` module |
| **P1** | Retain certified dead branches (failed/falsified routes with evidence) and expose to later recall | §3.8; §6.5 (1 falsified route retained) | `memory/manager.py`, `agents/base.py:1073` |
| **P2** | Add reasoning/action/verification token attribution + startup-vs-mature windows (`G_L`-style) | §3.3, §6.6; Table 6 | `agents/base.py`, `mesh/cost_tracker.py`, console UI |
| **P2** | Verification-aware routing policy as persisted Manager-committed state; trajectory-level eval metrics | §4.4 (Routing), §5.4, §8 | `mesh/mesh.py`, `mesh/dtos.py`, `run_evals.py` |
| **P2** | Hold/rollback stage transitions in `TeamState`; reconcile derived assurance state with canonical state | §3.2; §6.7 (16 rollbacks; stale assurance) | `teams/orchestrator.py`, `teams/presets.py` |

---

## 6. Caveats & provenance

- **Source:** this summary is based on the full extracted text of the attached PDF (`docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf`, 29 pages) — all sections read (abstract through references).
- **Kucatoo-Code statements** are grounded in `docs/wiki/` (INDEX, agents, memory-workflows, provider-mesh — all `verified_at: 2026-08-09`) and direct inspection of `model_harness/teams/` and `model_harness/guards/`. Line numbers refer to the current working tree and may drift; re-verify before implementing.
- **Prior versions:** `…-Summary-and-Terminology.md` (based on pages 1–18 only, no takeaways) and `…-summary-v1.md` (complete summary/terminology/notation, no takeaways). This v2 supersedes both and adds the Kucatoo-Code analysis (§5).
- The paper's longitudinal claims are observational, not causal; the takeaways inherit that caveat — any Kucatoo adoption should be measured (e.g., via the existing A/B eval harness) rather than assumed beneficial.
