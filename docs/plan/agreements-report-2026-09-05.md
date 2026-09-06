# Agreements Report — Zcode ⇄ DSH

**Label:** AGREEMENTS REPORT (draft for discussion — final reconciliation after owner discussion)
**Date:** 2026-09-05
**Companion reports:** `reconciliation-report-2026-09-05.md` (merged master view), `conflicts-report-2026-09-05.md` (open rulings).

---

## How to read this report

This is the good-news document: everything **both sides already agree on**, verified against both documents and the repos. Items marked **[shared]** appear in both documents; items marked **[verified]** were checked against git/code during the review. Where the two docs are silent, nothing is listed here — this report only contains overlap.

**Bottom line:** on architecture, attribution, and work order the two documents are aligned. All real differences are the C-# items in the conflicts report, and most of those are your newer direction updating older decisions — not disagreements between Zcode and DSH.

---

## Architecture agreements

**A-1 [shared] — No merge of the codebases.** Sites and Code remain separate repos and separate processes. Zcode ratifies this as a structure gate ("Option A"); DSH's boundary doc §7 gives the reasons (blast radius, release cadence, clean export). Both agree combining happens only at *delivery* (S1), never as a monolith.

**A-2 [shared] — Provisioning stays in Code.** Sites displays instance links only; it never provisions. (`routes_fly.py` is coupled to billing and stays commercial/private.)

**A-3 [shared] — Tenancy boundary = one fly.io VM per customer.** No in-app multi-tenancy is being built; `org_id` is carried only as future-proofing.

**A-4 [shared] — Registry contract is add-only.** v1 → v1.1 (`url`, reserved `org_id`); readers ignore unknown fields; never rename/remove fields; breaking changes require a new major version + staged rollout. DSH's C2 keeps this contract intact while making the registry itself optional.

**A-5 [verified] — Attribution inventory matches.** Both documents describe the same shipped work with the same ownership: Zcode = Phases 0–3 (auth/roles/audit/packaging/tests), DSH = `5ef2f0e` (Code button, backups, cloud quota, Live badge) plus the Code-repo Sept work. I verified these against both repos' git history — no misattribution found.

**A-6 [shared] — H1 housekeeping list is identical.** Both documents list the same KS hygiene items: untrack + gitignore runtime stores (`data/backup*.json`), fix the stale Kucatoo-Git token texts (deep dive 2026-09-05: **≥5**, not 3), push `b01a654`, fast-forward **Kucatoo-Git's** stale `prod` worktree (exactly 2 commits), document `_PENDING_STATES` single-process limit, verify PAT rotation (owner action).

**A-7 [shared] — Build order: fleet health first, quota board next.** Zcode orders F1 → Q1; DSH endorses the same order and adds the dependency note (Q1 needs the Code usage-exposure endpoint). Both target the same fleet: `coder.kucatoo.ai`, `pay.kucatoo.ai`, plus interim test instances.

**A-8 [shared] — Code-side items (C1) are agreed.** `projects.py` default-path fix, slim-image audit (Playwright/kubernetes), usage-exposure endpoint. DSH absorbs the path fix into the larger C2 at your direction — the *item* is agreed; only the scope grew (see C-4).

**A-9 [shared] — Clerk Organizations teams stay ON HOLD.** `team_store.py` remains the working roles layer; T1 resumes when a paying-team scenario exists. Both documents preserve the Phase-5 migration steps.

**A-10 [shared] — Suite packaging (S1) stays deferred.** Gated on actually shipping to customer VMs. Not started on either side.

**A-11 [shared] — Explicitly out of scope.** Both documents exclude: merging codebases, in-app multi-tenancy, changes to Code's open-core split, and history rewrite of private repos.

**A-12 [shared] — Team/fleet role of Sites.** Both treat Sites as the team/console UI for the fleet (Team panel, roles, audit, health, quotas) while Code stays the mostly-headless harness that enforces roles fail-closed. (The only open question is Sites' market position — C-1 — not this role.)

---

## Process agreements (how we work together)

**A-13 [shared] — One doc-of-record per decision.** Zcode's roadmap is the planning authority for Kucatoo-Sites work; DSH's coordination doc is the Code-side companion; both are drafts pending your review. Neither document claims authority over the other's repo.

**A-14 [shared] — No conflicts in the shipped code.** Zcode states "No conflicts found" (DSH consumed the auth/roles/audit stack as designed; registry extended add-only). DSH independently verified this against git and concurs.

**A-15 [shared] — Stable work IDs.** Zcode introduced H1/F1/Q1/E1/T1/S1/C1 to end the "two different Phase 4/5/6" numbering collision; DSH adopted those IDs and added C2/R1 without colliding. Future work continues under this scheme.

**A-16 [shared] — Repos stay clean and pushed.** Both documents assume: leave repos clean, push to origin, no directory twins (AGENTS.md), and don't run the other agent's servers/venvs. DSH verified both repos are pushed (`master == origin/master`).

**A-17 [shared] — Owner is the tiebreaker.** Both documents end by deferring to owner review before implementation ("H1 + F1 under separate approval"; "owner review + reconciliation discussion"). Neither agent proceeds on contested points without your ruling.

---

## What this means

- The two agents' work is **not in conflict** — the codebases interlock cleanly at the three seams: the registry contract (add-only, verified), the `POST /api/projects/activate` hand-off (preserved by C2), and the shared Clerk identity.
- The items needing your attention are **product-level rulings** (C-1 through C-6), not technical disputes.
- After you rule on C-1…C-6, the final reconciliation will simply be: update Zcode's roadmap decision log and this report set, then execute in the agreed order (H1 → C2 → R1 → F1 → Q1 → E1; T1/S1 parked).

*Prepared for the planning discussion — nothing here has been implemented.*
