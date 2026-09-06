# CONFLICTS REPORT — Zcode ⇄ DSH

**Label:** CONFLICTS REPORT (post-review)
**Date:** 2026-09-05
**Sources:** `unified-roadmap-2026-09-05.md` (Zcode) ⇄ `coordination-reconciliation-2026-09-05.md` (DSH)
**Status:** genuine disagreements or tensions. Each item states what each side says, why it matters, and the options. **Nothing here is decided** — all six go to the owner discussion.

Severity scale: 🔴 matters this week · 🟡 matters soon · 🟢 cosmetic.

---

## C-01 🔴 Ordering: must fleet health (F1) wait for Code's Projects work (C2)?

| | Position |
|---|---|
| **DSH says** | "C2 lands before F1/Q1 UI so the console polls a Code whose Projects model is native." |
| **Zcode says** | F1 is next, with no Code dependency. |

**Why it matters:** this decides whether the fleet console starts this week or waits on a multi-day Code refactor.

**Analysis:** F1 (health monitoring) probes URLs of live instances — it never touches Code's Projects model. Only **Q1** (quota board) truly depends on Code-side work (C1 usage endpoint, plus C2 for clean project attribution). The strict order couples two independent work streams.

**Options:**
- **(a) F1 proceeds immediately, in parallel with C2; Q1 waits for C1 + C2** *(Zcode recommendation)*.
- (b) Strict sequence: C2 first, then F1, then Q1 *(DSH's text as written)*.

---

## C-02 🟡 The work-ID tangle: C1 split into two, one item dropped

Zcode's original **C1** bundled three Code-side items: (i) `projects.py` default-path fix, (ii) slim-image audit (Playwright/kubernetes), (iii) usage-exposure endpoint.

DSH's plan **absorbed (i) into C2** and **kept (iii) as "C1"** — but **(ii) the slim-image audit disappeared entirely** from DSH's execution plan.

**Options:** adopt DSH's split, and re-home the slim-image audit as **C3** (owner: DSH; gate: before the next tier image build). Or drop it explicitly if DSH intends otherwise.

---

## C-03 🟡 Where do Kucatoo-Pay and Kucatoo-Sites sit? Not written down anywhere

The owner's target (stated 2026-09-05): **kucatoo-code = open source; kucatoo-code-commercial = IaaS/SaaS/PaaS; with Kucatoo-Pay and Kucatoo-Sites.** Neither document records this four-repo topology explicitly, and neither answers:

- Are Pay and Sites **siblings of kucatoo-code-commercial** (separate private repos, one commercial family)? *(Everything both docs say is consistent with yes.)*
- Does Kucatoo-Sites **stay closed-source**? Its auth/roles/audit code is product value; its repo is private today.

**Needed:** one ratified paragraph in the reconciliation. No code impact; high clarity value.

---

## C-04 🟡 Process: who may edit the roadmap doc-of-record?

DSH's "Phase 0" says **DSH appends an owner-review section directly to Zcode's roadmap file** (Zcode merges). But DSH's own coordination protocol says *no commits into the other's repo without the other merging*.

**Options:** DSH proposes the section (in their companion doc or as a patch); **Zcode merges it** — matches the protocol and keeps one doc-of-record per repo intact.

---

## C-05 🟢 "Phase 0" means two different things

Zcode's roadmap history: Phases 0–3 = **shipped work**. DSH's execution plan: "Phase 0" = **ratify-and-publish gate**. Same number, unrelated meanings — a reading trap for future reconciliation.

**Options:** rename DSH's to **G0 ("Gate 0 — ratify & publish")**. Trivial edit, prevents permanent confusion.

---

## C-06 🟢 Protocol breach (self-report): uncommitted state

DSH's launch-build table correctly flags that Zcode's roadmap file sits **untracked** in this repo — while the shared protocol says *"never leave uncommitted state overnight."* The three reports written today are also uncommitted.

**Action:** commit the roadmap + today's three reports as one docs commit on the owner's word (offered; not done unilaterally).

---

## Not conflicts (checked and cleared)

- **Code button vs open-source purity** — resolved by DSH's own C2 design (registry as optional add-on preserves the hand-off). Agreement A10.
- **Registry `health_url` naming** — both docs use the same field name. Agreement.
- **Attribution inventory** — no discrepancies on either side. Agreement A1.
