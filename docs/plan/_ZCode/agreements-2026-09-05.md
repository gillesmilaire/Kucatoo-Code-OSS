# AGREEMENTS REPORT — Zcode ⇄ DSH

**Label:** AGREEMENTS REPORT (post-review)
**Date:** 2026-09-05
**Sources:** `unified-roadmap-2026-09-05.md` (Zcode, this repo) ⇄ `Kucatoo-Code/dev/docs/plan/coordination-reconciliation-2026-09-05.md` (DSH)
**Status:** verified agreements — both sides independently reached the same position. No action needed; these carry into the reconciliation as settled.

---

## A1. Both harnesses verified the same facts

Both documents independently audited the two repos and reached identical conclusions:

- Zcode's Phases 0–3 (auth, roles, audit, fly packaging) and DSH's `5ef2f0e` (Code button, backups, storage quota, Live badge) **do not conflict anywhere**.
- DSH's commit consumed the Zcode foundation exactly as designed: role gates extended in place, registry extended add-only, every new action journaled.

## A2. One shared work-ID system

DSH adopted Zcode's stable IDs unchanged: **H1** (housekeeping), **F1** (fleet health), **Q1** (LLM quota board), **E1** (cloud parity), **T1** (Clerk Organizations, on hold), **S1** (suite packaging, deferred). No disagreement over what any of these are.

## A3. Same fleet vision

Both docs define the fleet as the **product fleet** — `coder.kucatoo.ai`, `pay.kucatoo.ai`, plus interim test Kucatoo-Code instances — and **Kucatoo-Sites as the fleet console** for it (health first, quota board next, cloud parity later).

## A4. Registry contract discipline

Add-only evolution is respected by both sides: v1 (base) → v1.1 (`url` + reserved `org_id`, live) → v1.2 (`health_url`, proposed in F1). Verified today: 24 registry entries, `url` written but null — ready for F1.

## A5. Structure decisions already ratified

- **Separate products, no merge** (ratified by owner 2026-09-05; closes the old structure gate).
- **Provisioning stays in Kucatoo-Code** (billing-coupled); Sites displays instance links only.
- **Tenancy boundary = one fly.io VM per customer.**

## A6. Teams approach

Clerk Organizations is the designed end-state for teams but **ON HOLD**; `team_store.py` remains the working roles layer. Identical position in both docs.

## A7. Housekeeping list is identical

Both docs list the same H1 items: verify PAT rotation (owner action), untrack runtime files, fix 3 stale token texts in Kucatoo-Git, push `b01a654`, fast-forward the `prod` worktree, document the `_PENDING_STATES` single-process limit.

## A8. Ownership split

**Kucatoo-Code `dev/master` = DSH. Kucatoo-Sites repo = Zcode.** Matches how both sides have actually worked (neither has committed inside the other's repo).

## A9. Quota board dependency acknowledged by both

Q1 needs a **Code-side usage-exposure endpoint** (Zcode's C1 item) before the quota board can poll real data. DSH explicitly commits to providing it.

## A10. Open-source purity, same direction

DSH's C2 ("remove the Kucatoo-Sites default from Code's public core; Projects become native; registry becomes an optional add-on") **absorbs and completes** Zcode's C1 default-path fix — and both docs preserve the Sites→Code hand-off (Code button) via the optional registry add-on. This matches the owner's target: **kucatoo-code = clean open source; Sites/Pay/commercial = the private product family.**
