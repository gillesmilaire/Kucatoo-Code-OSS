# Conflicts Report — Zcode ⇄ DSH

**Label:** CONFLICTS REPORT (draft for discussion — final reconciliation after owner discussion)
**Date:** 2026-09-05
**Companion reports:** `reconciliation-report-2026-09-05.md` (merged master view), `agreements-report-2026-09-05.md` (where both sides agree).

---

## How to read this report

Each conflict has the same shape, so you can skim fast:

> **What Zcode says** · **What DSH says** · **Why it matters** · **Options** · **Recommendation** · **Needs owner ruling**

Conflicts here are **not fights** — most are (a) your newer direction overturning an older decision, or (b) one document being silent where the other speaks. Each one ends in a question only you can answer.

---

## C-1 — What Kucatoo-Sites IS (standalone public product vs. commercial-suite component)

- **What Zcode says:** "Sites = separate marketable product; no merge with Code" — RATIFIED 2026-09-05 as a structure gate. (Older DSH docs, 09-01, went further: Sites = *public MIT, self-hostable on-ramp*, the natural public entry point.)
- **What DSH says:** `integration-boundary-2026-09-01.md` §1/§6 plan Sites as the public MIT front door with a later "Try Kucatoo-Code" funnel to the paid product.
- **Why it matters:** Your 09-05 statement — *"kucatoo-code-commercial as the IaaS, SaaS and PaaS with Kucatoo-Pay and Kucatoo-Sites"* — positions Sites as a **component of the commercial stack**, not a public standalone product. That overturns the 09-01 public-MIT plan and, arguably, the "separate *marketable* product" framing. The code-level decision ("separate codebases/processes, no merge") is unaffected and still sound — this conflict is about **positioning and licensing**, not architecture.
- **Options:**
  1. Sites = private component of the commercial suite (matches your 09-05 statement; simplest). *(Recommended)*
  2. Sites = separate product, privately sold (Zcode's ratified framing).
  3. Sites = public MIT on-ramp (the 09-01 plan — now stale).
- **Recommendation:** Option 1. Keep the repo and process separate (blast radius, release cadence) but treat Sites as part of the commercial product. This also automatically resolves the older "should Sites be public?" question as "no."
- **Needs owner ruling:** Yes — one sentence confirming Sites' position.

---

## C-2 — Repository naming: `kucatoo-code` vs `Kucatoo-Code`

- **What Zcode says:** Uses `Kucatoo-Sites` / `Kucatoo-Code` mixed-case names throughout.
- **What DSH says:** Two-repo runbook plans: private source of truth = `kucatoo-code-commercial` (new repo), OSS export target = `gillesmilaire/Kucatoo-Code` (existing, private until trademark).
- **Why it matters:** You now say the open source is **`kucatoo-code`**. Today's `dev` origin points at `gillesmilaire/Kucatoo-Code`, which the runbook treats as the *OSS export* target — but that repo currently *contains the full commercial tree* (web app, billing, etc.), so it is not yet the OSS. Names and roles need to line up before any push/flip: which GitHub repo is the OSS (`kucatoo-code`?), which is the commercial source of truth (`kucatoo-code-commercial`), and what happens to the existing `gillesmilaire/Kucatoo-Code` repo (rename it, repurpose it as OSS, or archive).
- **Why it matters (plain):** If we repoint remotes wrong, we could push commercial code to the future-OSS repo — exactly the mistake the export design exists to prevent.
- **Options:**
  1. `gillesmilaire/Kucatoo-Code` → renamed/recreated as `kucatoo-code` = OSS export only; new private `kucatoo-code-commercial` = source of truth; today's `dev`/`prod` remotes repoint to it. *(Recommended — matches the runbook's Phase 1 plus your naming)*
  2. Keep `Kucatoo-Code` casing and only add the commercial remote.
- **Recommendation:** Option 1, executed only after you confirm the names.
- **Needs owner ruling:** Yes — exact GitHub repo names/roles.

---

## C-3 — Where does Kucatoo-Pay live?

- **What Zcode says:** Mentions Pay only as a data source ("Pay entitlements" feeding Q1). Says nothing about its repo/home.
- **What DSH says:** `coordination-reconciliation` doc mentions Pay as part of the commercial picture; the 09-01 boundary docs list Pay as an existing separate repo but never decide its placement in the new topology.
- **Why it matters:** Your model says the commercial = IaaS/SaaS/PaaS **with Kucatoo-Pay and Kucatoo-Sites**. Both documents are silent on whether Pay stays a separate repo bundled at delivery (like Sites) or is folded into the commercial repo. This is the one real **gap** in both docs — it must be decided before the topology is final.
- **Options:**
  1. Keep Pay as its own repo, bundled at delivery (same pattern as Sites: separate codebases, combined deployment). *(Recommended — Pay is live and working; folding it in now buys nothing and risks the billing path)*
  2. Fold Pay into `kucatoo-code-commercial` monorepo.
- **Recommendation:** Option 1.
- **Needs owner ruling:** Yes.

---

## C-4 — Scope of the "Projects" change (C2) vs Zcode's ratified structure gate

- **What Zcode says:** C1 (Code-side items) runs "only when next touching Code, per the ratified split"; roadmap lists "changes to Code's open-core split" as explicitly out of scope. Zcode's doc does not know about your 09-05 Projects request.
- **What DSH says:** C2 = decouple Projects from the Kucatoo-Sites registry, add "New project" at the workspace root, remove the hardcoded KS default path from `projects.py`/`factory.py` (public core), keep the registry as an optional add-on.
- **Why it matters:** C2 goes beyond Zcode's C1 (a one-line path fix) — it changes Code's public-core default behavior and the web UI's Projects surface, and it changes the role of the registry from *the* project list to an *optional extra*. It touches the open-core boundary's edge (`projects.py` ships in the OSS export). It is justified by your direct instruction, so the right move is to record it as a decision that **supersedes** the "don't touch Code now" gate, not to call it a violation.
- **Options:**
  1. Accept C2 as owner-directed work, with Zcode reviewing only the registry-contract compatibility part. *(Recommended)*
  2. Shrink to C1 (path fix only) and leave Projects registry-dependent.
- **Recommendation:** Option 1 — your stated goal ("open source and all instances we sell should not depend on Kucatoo-Sites") cannot be met by C1 alone.
- **Needs owner ruling:** Yes — ratify C2 scope.

---

## C-5 — What "open source" includes (Option A vs. opening more)

- **What Zcode says:** Ratified Option A = whole web app is commercial; OSS = harness primitives (implicitly, via "no changes to Code's open-core split").
- **What DSH says:** Option A is the current split; the OSS export excludes `model_harness/web/`, templates, static. DSH notes the "web seam may reopen publicly later" as future roadmap.
- **Why it matters:** You said "**kucatoo-code as the open source**." Under Option A, the OSS has no web UI at all — so the "Projects" feature you discussed exists only in the commercial product, while the OSS merely needs its *core* (factory/projects) to stop referencing Kucatoo-Sites. If you intend the OSS to eventually include a usable web app (basic UI), that changes Option A and C2's design (which currently keeps the UI private).
- **Options:**
  1. OSS = harness library only (Option A unchanged); C2 still fixes the core so the library never looks for Sites. *(Recommended for now — cleanest, no re-architecture)*
  2. OSS = library + a minimal self-host web UI later (reopen the seam) — a bigger, later decision; C2 should be designed so it doesn't block it.
- **Recommendation:** Option 1 now; note Option 2 as a future possibility so C2 doesn't paint us into a corner (it doesn't — native Projects is the natural primitive for a future OSS UI).
- **Needs owner ruling:** Yes — confirm what "open source" covers today.

---

## C-6 — Projects UI end-state (unified picker vs. two-mode)

- **What Zcode says:** Silent — the doc predates the request.
- **What DSH says:** Recommends end-state = one picker listing root-level projects (+ optional "Registered" section when a registry exists) with a **"New project"** button; notes a smaller-diff alternative (keep Workspaces|Projects toggle, just add the create action).
- **Why it matters:** This is a pure product-UX choice you asked us to advise on. My recommendation is the unified picker because two overlapping selectors (Workspaces and Projects) confuse users once both mean "a folder at the root."
- **Options:** (1) unified picker + "New project" *(recommended)*; (2) minimal two-mode change.
- **Needs owner ruling:** **RULED 2026-09-05 (owner):** Option 1 — unified picker + "New project". DSH proceeds with this design in C2; the registry, when present, appears as an optional "Registered" section.

---

## C-7 — Beta/stage-beta naming overlap between repos (clarity warning, not a real conflict)

- **What Zcode says:** H1 includes "fast-forward `prod` worktree" — but that is **Kucatoo-Git's** prod worktree (in the Kucatoo-Git context), not Code's.
- **What DSH says:** R1 includes "re-point `stage-beta`" — that is **Kucatoo-Code's** beta worktree.
- **Why it matters:** Both documents use "prod"/"beta worktree" language about *different repos*. When we execute H1 and R1 in parallel, a reader could fast-forward the wrong worktree. This report flags it so nobody acts on the wrong path; the reconciliation report's §6 table names each repo explicitly.
- **Recommendation:** In every future doc/commit message, always prefix the repo name ("KS:", "Code:", "Kucatoo-Git:", "Pay:").
- **Needs owner ruling:** No — a discipline note.

---

## Summary table of rulings needed

| ID | One-line question |
|---|---|
| C-1 | Is Kucatoo-Sites a commercial-suite component (not a public product)? |
| C-2 | Confirm GitHub names: `kucatoo-code` = OSS, `kucatoo-code-commercial` = source of truth? |
| C-3 | Does Kucatoo-Pay stay a separate repo bundled at delivery? |
| C-4 | Ratify C2 scope (native Projects, registry optional)? |
| C-5 | Is the OSS still harness-library-only (Option A)? |
| C-6 | **RULED:** unified picker + "New project" (recommended) |
