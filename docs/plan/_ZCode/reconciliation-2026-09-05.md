# RECONCILATION REPORT — Zcode ⇄ DSH (DRAFT)

**Label:** RECONCILATION REPORT — DRAFT, final version after owner discussion
**Date:** 2026-09-05
**Inputs:** `unified-roadmap-2026-09-05.md` (Zcode) · `coordination-reconciliation-2026-09-05.md` (DSH) · `agreements-2026-09-05.md` · `conflicts-2026-09-05.md` · owner's structure statement (2026-09-05)
**Status:** proposal only. Nothing below is final until the owner discussion closes it.

---

## 1. The four-repo topology (per owner statement, pending ratification)

| Repo | Visibility | Role |
|---|---|---|
| **kucatoo-code** | Public, MIT | The open-source harness core. Must stand alone: native Projects, no Kucatoo-Sites references (C2 ensures this). |
| **kucatoo-code-commercial** | Private | The IaaS / SaaS / PaaS control plane — hosting, billing integration, provisioning, fleet telemetry (per the open-core split plan). |
| **Kucatoo-Pay** | Private | Billing hub (Stripe, entitlements). Sibling in the commercial family. |
| **Kucatoo-Sites** | Private | Fleet console + lightweight on-ramp product. Sibling in the commercial family. Stays closed-source (its auth/roles/audit stack is product value). |

Tenancy boundary: one fly.io VM per customer. These four repos are the whole map — no merges between them, ever (ratified).

## 2. Unified work register (single source after this discussion)

| ID | Work | Owner | Depends on | State |
|---|---|---|---|---|
| — | Phases 0–3 (auth, roles, audit, fly packaging) | Zcode | — | **shipped** |
| — | Fleet upgrade `5ef2f0e` (Code button, backups, storage quota, Live badge) | DSH | — | **shipped** |
| **G0** | Ratify & publish both roadmaps (was DSH's "Phase 0") | owner | — | ready now |
| **H1** | Kucatoo-Sites housekeeping (untrack runtime files, stale texts, push `b01a654`, `prod` fast-forward, `_PENDING_STATES` note, PAT verify) | Zcode (PAT: owner) | — | ready now |
| **C2** | Native Projects decoupling in Code (absorbs the registry default-path fix) | DSH | G0 | ready now |
| **C1** | Code usage-exposure endpoint (feeds Q1) | DSH | G0 | before Q1 |
| **C3** | Slim-image audit (Playwright/kubernetes out of slim) — re-homed | DSH | — | gate: next tier image build |
| **R1** | Release pipeline (smoke master → tag v1.1.3 → re-point `stage-beta` → promote prod → fly deploy) | owner + DSH | owner smoke test | gated |
| **F1** | Fleet health monitoring (registry v1.2 `health_url`, `/api/health`, table⇄cards, manager metrics, OS-links) | Zcode | **nothing** (see §3) | ready now |
| **Q1** | LLM quota temporal board (poll Code, 5-hour/daily/weekly/monthly windows, 1–3 active slots + attribution) | Zcode | C1 + C2 | after C1/C2 |
| **E1** | Cloud parity for the console | Zcode | F1, Q1 | later |
| **T1** | Clerk Organizations teams | either | paying-team scenario | **on hold** |
| **S1** | Suite packaging (Sites into customer VMs) | either | shipping to customers | **deferred** |

## 3. Ordering proposal (resolves conflict C-01)

```
G0 ──┬── H1 (Zcode, KS repo)          ─ independent
     ├── C2 (DSH, Code repo)          ─ independent
     ├── R1 (owner smoke test first)  ─ independent
     └── F1 (Zcode, KS repo)          ─ independent of all Code work
                 │
   C1 (DSH, after G0) ──┐
   C2 ──────────────────┴──► Q1 (Zcode) ──► E1
```

**Rationale:** F1 probes live URLs — it has no dependency on Code's Projects model. Only Q1 needs C1 (data) and C2 (clean project attribution). Running F1 in parallel with C2 loses nothing and keeps the fleet console moving this week.

## 4. Process rules (DSH's protocol, accepted as-is, plus one amendment)

1. One doc-of-record per decision; owner-confirmed.
2. Ownership: Code `dev/master` = DSH; Kucatoo-Sites repo = Zcode.
3. **Amendment (resolves C-04):** cross-repo document edits are proposed by the author and merged by the repo's owner — no direct appends.
4. Tags/promotions only by owner or DSH (R1).
5. Anti-race: pull before committing; no uncommitted state overnight (Zcode will comply — see C-06); never touch the other repo's `.venv`/`.pytest_cache`.
6. Attribution marks (commit trailers / roadmap notes) on all work.

## 5. Added verification item for C2 (protects the commercial side)

Acceptance test: **OSS-mode Code without any registry** — native Projects list works, "New project" works, zero Kucatoo-Sites path references. **With registry** — registered entries appear tagged and the Sites→Code hand-off (Code button) still works. One test, both worlds.

## 6. Questions for the owner discussion

From DSH's document:
1. "Launch builds" = prod (v1.1.2) + beta (`stage-beta`) worktrees and release tags — correct?
2. Is beta still the intended staging target?
3. Projects end-state UI: unified picker + "New project" (DSH's recommendation) or the minimal two-mode change?

From this reconciliation:
4. Ratify the four-repo topology above, incl. **Kucatoo-Sites stays closed-source**?
5. Approve F1 starting immediately in parallel with C2 (C-01)?
6. Re-home the slim-image audit as C3 (C-02)?
7. Owner's word to commit the roadmap + today's three reports (C-06)?

## 7. On approval, the first moves are

- **G0:** owner answers §6; DSH's owner-review section merged into the roadmap via the amended process; both docs marked RATIFIED.
- **Zcode:** commit roadmap + reports (H1's first act), then H1 → F1.
- **DSH:** C2 begins on Code; C1 scoped for Q1.
