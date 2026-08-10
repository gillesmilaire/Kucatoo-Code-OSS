# Argus: A General-Purpose Agentic Runtime — Summary & Terminology

## Source Document

- **File:** `docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1.pdf` (the attached document)
- **Title:** *Argus: A General-Purpose Agentic Runtime for Long-Horizon Reasoning — Verification-Guided Persistence, Pivoting, and Runtime Self-Evolution*
- **Type:** Argus Technical Report, Aug 2026 (arXiv:2608.05144v1 [cs.AI], 5 Aug 2026)
- **Authors:** Boxiu Li, Zimo Wen, Yijia Fan, Junxiang Lei, Sufeng Guo, Jiaao Wu, Ruize Tang, Mukai Li, Yifei Shen, Xiaoyu Chen, Wanbo Zhang, Runjing Gu, Yifei Gao, Yuheng Wu, Xuyao Huang, Zelong Zhao, Jiachen Zhang, Shibo Hu, Hangxi Guo, Yilin Chen, Yuzhe Zhang, Fan Yang, Chuan Wen, Xian Zhang†, Xuanhe Zhou, Zhijie Deng† († corresponding: zhxian@microsoft.com, zhijied@sjtu.edu.cn)
- **Affiliations:** Microsoft; Shanghai Jiao Tong University; Fudan University; Nanjing University; Tsinghua University; The University of Hong Kong; Peking University; CUHK Shenzhen; Donghua University; Independent Researcher
- **Links:** argusbot.cn · github.com/lbx154/Argus · youtu.be/i8Qy9HCboQE
- **Note:** This summary is based on the extracted text of pages 1–18 of 29 (abstract through Section 6.8, "ACE-2"). Later sections (7–9: interpretation, limitations, conclusions) and appendices were not fully captured in extraction.

---

## Executive Summary

**Core thesis.** Long-horizon reasoning is not about pushing farther along a fixed route. A capable agentic runtime must **persist** while evidence supports the current approach, but **pivot** when measurements expose a failed route, a hidden constraint, or a misspecified objective. Because unrestricted pivoting is externally indistinguishable from rationalized failure, every material change must be **evidence-backed, role-gated, and recorded**.

**The system.** Argus (Autonomous Research Generation and Understanding System) is a persistent, self-evolving, general-purpose agentic runtime. Four model-driven roles — **Manager, Planner, Engineer, Reviewer** — execute **bounded missions** over **durable project state**, operating across three planes: **control** (scheduling), **execution** (work and mission review), and **records** (immutable record, no completion authority). The working contract is formalized as **K_t = (ι, o_t, c_t, v_t)**: standing user intent, current operational objective, known constraints, and verification criteria. Intent stays stable; evidence may refine the operational objective. The analytical **ManagerAdmit** operator governs material contract refinements, requiring evidence, a recorded verdict, and authorized user/Manager authority.

**Verification-gated fixed-model runtime self-evolution.** Model weights never change (θ_{t+1} = θ_t). What evolves is the persistent runtime state **H_t = {Memory, Skills, Tools, Verifiers, Routing}**: candidate memories, skills, procedures, verifiers, routing decisions, and rejected routes become reusable only after role-owned review and, where available, task-native verifier evidence. Later missions thus begin from a changed search policy, not merely a longer transcript.

**Three failure properties the design addresses.** *Continuity* fails when transcripts are compacted and the evidence motivating a revision disappears. *Acceptance* fails when the component doing the work also declares it complete. *Experience* fails when only the final artifact survives and refuted routes cannot be cited later. Argus counters these with an append-only typed event trace, explicit verdict sources (independent Reviewer vs. permitted Engineer self-review), and retained failed branches.

**Key results.**

| Arena | Result | Comparison |
|---|---|---|
| SWE-Bench Pro (731 tasks, GPT-5.5/xhigh via Copilot) | ≈78% accuracy | Direct Copilot ≈59%; 1.41× aggregate tokens |
| SOL-ExecBench (B200, 101 GPU kernels) | Global #6; 2× #1; 7 top-3 | Two head-to-head wins over Recursive |
| nanochat B200 (5-min run) | 0.9636 BPB | Human best 0.9646 |
| nanochat H100 (5-min run) | 0.9855 BPB | Human best 0.9879 |
| nanoGPT speedrun (8×H100, N=10) | 79.77 s | Same-device human 80.18 s |
| AARRI-Bench (82 research-intern tasks) | 63/82 (76.8%) | Paper best 68.3% |
| Math-Reasoning Data synthesis | 28.0 pass@4−pass@1 gap | Arbor 20.83; Claude 8.33; Codex 6.25 |

**Longitudinal self-evolution evidence (SWE-Bench Pro).** Mature Waves (W19–22) use **21% fewer solve-input tokens** and **15% less active workflow time** per task than startup Waves (W1–6); W13–18 hit a 50% token reduction. The trajectory is not monotone — the late difficult-task window (W23–24) rebounds — and the analysis is observational, not a controlled frozen-state replay.

**Reviewer routing and recovery.** Of 731 tasks: 466 (63.7%) used an independent Reviewer, 265 (36.3%) used Engineer self-review. Routed tasks cost 2.75× tokens and 1.80× time (harder workload). The Reviewer withheld completion on 43 tasks; 34 later passed the official verifier and 22 completed the strict continue→revision→done rescue loop; 35 tasks were declared **blocked** rather than falsely completed.

**Vertical evidence.**
- *Mathematical campaign (Erdős–Gyárfás):* one falsified route retained plus six proof-backed frontier updates (including a 27→25 threshold strengthening and two bridge lemmas); work attribution ≈56% direct across reasoning, verification, and action.
- *Paper production:* six projects (evaluation reliability, vision–language matching, test-time adaptation, GUI agents, multimodal hallucination, quantization) — 6/6 pipelines to submission, 640 campaign-hours, 254 bounded missions, 576 Engineer rounds, 286 Reviewer revisions, 89 session rolls, 16 Stage rollbacks. One campaign pivoted via 7 no-go rollbacks from a failed method search to a 4,500-row negative-results study, then repaired two late submission defects without resetting research state.
- *External adoption:* an Argus-optimized TileLang RWKV6 kernel was merged into `fla-org:main` (Flash Linear Attention, PR #1045).
- *Hardware (ACE-2):* Argus specified and verified an inference accelerator running Qwen2.5-0.5B end-to-end in W4A8 — 13,914/13,914 commands over ~1.24B simulator cycles, with content-hash-bound artifacts — certified for its demonstrated scope via mapped synthesis and static timing.
- *MLE-Bench Lite (in progress):* 9 Kaggle medals (3 gold, 3 silver, 3 bronze) awarded by the external grader, including a verification-gated route change on transparent-conductor after grader rejection.

**Contributions (C1–C7).** (1) Verified pivoting formalization over contract K_t with the ManagerAdmit operator; (2) typed, logged, role-owned surfaces for contract refinement and runtime self-evolution; (3) measurement of verification spend and refusal-to-terminate behavior; (4) the six-project paper-production case study; (5) a role-resolved mathematical campaign trace; (6) a seven-arena capability floor showing verification machinery does not cost end-task performance; (7) external adoption of an Argus artifact.

**Significance.** Argus reframes agent self-improvement as a governance problem: persistence and pivoting are safe only when changes are evidence-backed, role-gated, and recorded. Retained trajectories double as structured data for future supervised and reinforcement learning (a stated research hypothesis; the current runtime keeps the model fixed).

---

## Terminology / Dictionary of Terms

### Core Concepts

| Term | Definition |
|---|---|
| **Argus** | Autonomous Research Generation and Understanding System — the general-purpose agentic runtime presented in the report. |
| **Agentic runtime** | The persistent execution environment (control, execution, and record planes) in which model-driven roles run missions; the layer beneath any single workflow. |
| **Long-horizon reasoning** | Work requiring many dependent iterations over hours or days, during which the operational objective itself may need revision. |
| **Dense-intelligence task** | A task sustaining high-frequency reasoning, tool use, verification, and iteration until a measurable result; requires T1 Invention, T2 Long horizon, T3 Verifiability. |
| **Campaign** | The long-lived unit of work: a persisted identity plus objective, divided into bounded missions, with a resource budget B and evaluation procedure f. |
| **Bounded mission** | A unit of work (indexed t) that must terminate, pause, or transfer control explicitly; continuity lives in campaign state, not in an unbounded model session. |
| **Stage** | Manager-controlled campaign phase. Research vertical stages: research → plan → benchmark → run → analysis → draft → review → submission. Legal transitions: hold, advance, or rollback. |
| **Stage rollback (no-go rollback)** | A Manager decision returning the campaign to an earlier stage when evidence invalidates the current route (e.g., 7 no-go rollbacks in the hallucination campaign). |
| **Wave** | A sequential batch of SWE-Bench Pro tasks used for longitudinal analysis; grouped into windows W1–6 (startup), W7–12 (early reuse), W13–18 (composition shift), W19–22 (mature), W23–24 (late difficult). |

### The Working Contract

| Term | Definition |
|---|---|
| **K_t = (ι, o_t, c_t, v_t)** | The report-level working contract at mission t: standing intent, operational objective, known constraints, verification criteria. |
| **ι (iota) — standing intent** | The stable user intent the campaign must preserve; never silently changed. |
| **o_t — operational objective** | The current working objective, which evidence may legitimately refine. |
| **c_t — constraints** | The set of known constraints at mission t. |
| **v_t — verification criteria** | The criteria by which mission-t outcomes are judged. |
| **X_t** | User-visible decision state: explicit clarifications, priorities, and unresolved questions. |
| **ManagerAdmit** | The analytical operator admitting a material contract refinement: (X_{t+1}, K_{t+1}) = ManagerAdmit(X_t, K_t, K′_t, e_t, r_t, u_t). Requires proposed contract K′_t, evidence e_t, recorded outcome r_t, and authorized decision u_t. A normative projection over GoalContract revisions, operator questions, replanning, and provenance — not a single atomic production API. |
| **GoalContract** | The runtime's typed surface representing contract revisions with an author, a precondition, and an audit trail. |
| **Goal drift** | The failure mode where an objective degrades toward whatever the executor can finish; what verification-gated pivoting is designed to prevent. |
| **Verified pivoting** | An objective/route change supported by evidence that the previous route was unreachable or misspecified, admitted through an explicit role boundary, and recorded for later missions. |

### Roles (M–P–E⇄R)

| Term | Definition |
|---|---|
| **Manager (M)** | Anchors objective, lifetime, route, and campaign stage; the only role that changes campaign stage; commits routing policy; owns escalation pauses. |
| **Planner (P)** | Decomposes the reviewed state into bounded tasks and dependencies; authors task specifications; owns stage checklists; may propose but never certify. |
| **Engineer (E)** | Modifies artifacts, invokes tools, runs experiments for one round; selects structured `review=skip\|required`; may self-review only allowed low-risk bounded work with a passing verifier. |
| **Reviewer (R)** | Independently inspects artifacts and execution records when required or requested; returns `done`, `continue`, or `blocked` plus grounded next action and retained-state edits; final editor of the round's checkpoint when invoked. |
| **Recurrent role loop** | M→P→E⇄R→M applied repeatedly within a stage; Reviewer "continue" returns work to Engineer, "done"/"blocked" returns control to Manager. |
| **Engineer self-review** | Permitted completion path for low-risk bounded work; recorded as `review_source=engineer_self_review`; cannot be used for stage-closing or vertical-required review. |
| **Strict Reviewer rescue** | A task that completes the full continue→revision→done loop with a later Reviewer verdict of `done` (22 such tasks in SWE-Bench Pro). |
| **Blocked verdict** | An explicit declaration that the runtime cannot complete a task — a recorded non-claim rather than an unsupported completion (35 tasks). |

### Planes, State, and Persistence

| Term | Definition |
|---|---|
| **Control plane** | Owns campaign anchoring and scheduling. |
| **Execution plane** | Owns performing one bounded mission against real tools and artifacts, including mission review. |
| **Record plane** | Owns the immutable, append-only record; has no completion authority. |
| **H_t = {Memory, Skills, Tools, Verifiers, Routing}** | The persistent runtime state (later refined to include Q_t, task/evaluation definitions). Updated as H_{t+1} = U(H_t, τ_t, E_t, K_{t+1}); the update is partial. |
| **θ_{t+1} = θ_t** | Scope condition: model parameters remain fixed; all evolution happens in runtime state and control policy. |
| **Verification-gated fixed-model runtime self-evolution** | The central mechanism: candidate memories, skills, verifiers, routing decisions, and rejected routes become reusable only after task-native evidence checks and a commit by the authorized owner. |
| **Verification-guided vs. verification-gated** | "Guided" = the overall control policy deciding persist/stop/pivot; "gated" = the narrower admission condition on reusable state updates. "Reviewer-gated" refers only to the independent-Reviewer path; "external grader" only to a task-native evaluator outside the role loop. |
| **CHECKPOINT.md** | The ordinary shared file carrying durable state, evidence references, open questions, and next steps across fresh provider sessions. |
| **Append-only event tape** | The canonical typed trace; the more informative record (vs. the bounded reviewed checkpoint, its decision-useful compression). |
| **Session roll** | Rotation to a fresh provider session at a mission boundary while campaign identity persists (89 rolls across six paper campaigns). |
| **Escalation point** | An explicit operator-owned pause; mission execution is autonomous between these points. |

### Formal Measures (Sections 3.3–3.10)

| Term | Definition |
|---|---|
| **ρ_I (dense-intelligence density)** | Useful intelligence per unit wall-clock time: ρ_I(T) = (1/T)∫ Ṅ_tok(t)·η_r(t)·η_a(t)·η_v(t) dt. Stricter than token throughput. |
| **η_r / η_a / η_v** | Reasoning / action / verification efficiency: the token- or unit-weighted fraction of work converted into its intended function (direct vs. auxiliary vs. failed/no-op). Each ≈56% direct in the mathematical campaign. |
| **V_R(T) (research value)** | Accumulated value ∫ ρ_I(t)·ΔI(t)·p_valid(t)·η_reuse(t) dt — information gain × validity × reuse. |
| **D_process vs. D_final** | The typed process record {(s_k, a_k, e_k, r_k, ΔH_k)} strictly contains the final artifact {y*} (Eq. 10). |
| **Process-data dominance (Prop. 1)** | If Y = g(P), then R_q(P) ≤ R_q(Y) for every downstream decision problem q — a Blackwell-information ordering over research trajectories. |
| **ψ*_b (optimal compression)** | The context-budget-bounded compression of a process record minimizing downstream risk plus read cost (Eq. 12); justifies the checkpoint/tape split. |
| **G_L (discounted reuse value)** | Σ γ^{j−1}[R(H_t) − R(H_t ⊕ ΔH_t)] over the next L tasks; G_L > 0 means an admitted update genuinely compounds (reduces future loss); G_L < 0 is negative transfer. |
| **Y_PRI (verified reusable yield)** | Σ p_valid,t·[ΔI_t + λ_g·G_L(ΔH_t)] / Σ N_tok,t — validity-weighted immediate plus reuse value per token. |
| **Review as selective error correction** | Bayesian model (Eq. 15): accepted-state precision = αp / (αp + β(1−p)), where α = Reviewer sensitivity, β = false-acceptance rate; review helps iff α > β. |
| **Role-resolved vertical trace** | Projection φ(τ_t) = (m_t, p_t, x_t, r_t, ΔH_t) exposing Manager, Planner, Engineer, Reviewer actions and durable updates per mission. |

### Evaluation Terms

| Term | Definition |
|---|---|
| **SWE-Bench Pro** | Repository-level software-repair benchmark with executable acceptance tests; the 731-task arena enabling longitudinal analysis. |
| **Direct Copilot** | Baseline: GPT-5.5/xhigh on Copilot without the Argus harness (≈59% vs. Argus ≈78%; token ratio R_tok ≈ 1.41). |
| **SOL-ExecBench** | GPU-kernel optimization arena (B200, 101 kernels) measured against a speed-of-light bound; Argus reached global #6. |
| **BPB (bits per byte)** | Compression-oriented language-model validation metric used in nanochat arenas (lower is better). |
| **nanoGPT speedrun** | Arena: minimize time for an 8×H100 run to reach validation loss 3.28 (Argus 79.77 s vs. human 80.18 s). |
| **AARRI-Bench** | 82 granular research-intern tasks (Argus 76.8% vs. paper best 68.3%). |
| **Math-Reasoning Data synthesis** | Arbor-suite arena: generate AIME-style problems maximizing the pass@4−pass@1 gap (Argus 28.0). |
| **MLE-Bench Lite** | In-progress eighth arena: official MLE-Bench Low split with a Reviewer-approved medal gate; medals awarded by the external Kaggle grader. |
| **Solve input tokens (I_solve)** | All model-call tokens in an accepted task trajectory: routing, skill adaptation, execution, and review. |
| **Active workflow time (T_agent)** | Wall-clock workflow time excluding orchestration wait, environment prep, external verification, and knowledge maintenance. |
| **Capability floor** | The claim that verification machinery does not cost end-task performance, shown by one unified seven-arena table in native units. |
| **Vertical** | A deep single-domain campaign (mathematics, paper production, chip design, materials) testing whether retained state changes later research. |
| **Falsified route / certified dead branch** | A refuted approach retained in state as evidence, preventing repeated dead ends (e.g., the P13-free reduction killed by a 24-vertex witness). |
| **Frontier update / theorem-frontier delta** | A proof-backed strengthening of the campaign's accepted claim set (six in the math campaign, including the 27→25 threshold). |
| **ACE-2** | The Argus-designed W4A8 inference accelerator running Qwen2.5-0.5B end-to-end; certified for its demonstrated scope via mapped synthesis and static timing, with content-hash-bound artifacts. |
| **RWKV6 kernel (TileLang)** | Argus-optimized GPU kernel merged upstream into the Flash Linear Attention repository (`fla-org:main`, PR #1045) — external adoption evidence. |
| **W4A8** | 4-bit weights, 8-bit activations quantization scheme used by ACE-2. |
| **GPT-5.5 / GLM-5.2** | Backbone models: GPT-5.5 drove all Table-4 arenas; a separate GLM-5.2 (200K context, Claude Code backend) SWE-Bench Pro run reached 70.94% in progress, demonstrating backbone portability. |
| **Breadth evidence** | The seven-arena comparison cards with independent scales — explicitly not a single normalized leaderboard. |
| **Compounding intelligence** | Reframed as a counterfactual claim: reuse must outperform a frozen state on matched future tasks (measured via G_L), not assumed from accumulation alone. |

---

*Generated from the attached PDF source document listed above. Page references: abstract p.1; contributions C1–C7 pp.3–4; formulation §3 pp.5–9; runtime §4 pp.9–11; methodology §5 pp.11–13; results §6 pp.13–18.*
