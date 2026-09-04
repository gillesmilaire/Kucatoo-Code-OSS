# Open-Core Principles + Open Decisions — Kucatoo-Code

Status: **DECIDED — companion to open-core-split-2026-08-27.md.**  ·  2026-09-01

This note captures *why* the split exists and the decisions the split doc
leaves open. It is the tiebreaker used for every future "should this be
public?" question. The file-level split (`open-core-split-2026-08-27.md`) is
the implementation detail; this note is the intent.

## 1. The two sentences

- **Kucatoo-Code (MIT, public)** — *"Build on the complete harness primitives
  yourself: agents, memory, skills, tools, workflows — an importable,
  self-hostable library (no web app)."*
- **Kucatoo-Code Commercial (private)** — *"We run the product for you: the
  hosted web app, multi-tenant hosting, billing, and a memory system that gets
  smarter with every run, which is ours."*

> Note: the original wording said "run the full harness yourself." Option A
> (2026-09-01) moved the web app to the commercial side, so the OSS promise is
> "build on the primitives," not "run the hosted app." The web app may reopen
> publicly in the seam-refactor roadmap.

## 2. The invariant (tiebreaker rule)

> Open source is the **complete, importable harness library** (the
> primitives). Commercial is that same library, plus the **hosted web app**,
> **managed scale** (hosting/billing/multi-instance) and the **proprietary
> learning loop + its accumulated data**.

Differences are **additive, never subtractive**:

- A difference is **correct** if it makes the OSS library self-hostable, OR if
  it adds the hosted app / managed scale / the learning loop to Commercial.
- A difference is **wrong** if it removes a primitive from OSS just to cripple
  it or to force upgrades.

If a proposed split cannot be justified by the two sentences above, it should
not exist.

## 3. What the moat actually is (be clear-eyed)

Recuris is Apache-2.0, so its **code is not a proprietary moat** — anyone may
legally use Recuris. The commercial moat is three layers:

1. **Evolved Skill Memory packages** — proprietary **data**, the accumulated
   output of the meta-agent spend. Never exported. This is the real moat.
2. **The assembled, tuned system** — the evolution loop as a wired-together
   system, not any single file.
3. **Managed operations** — the hosted web app, hosting, billing,
   multi-instance provisioning, egress, SLA.

The MIT core is the raw material; the moat is **data + integration +
operations**, not the Apache-2.0 code or the MIT core.

## 4. Decisions resolved beyond the split doc

All four resolved 2026-09-01. None were code changes; they are policy
decisions.

### 4.1 Contributor rights — CLA / DCO — DECIDED: DCO-only

- **Decision (2026-09-01):** DCO (Developer Certificate of Origin) sign-off
  only; no CLA. MIT already permits use of contributions in the commercial
  repo, and the DCO gives provenance. Add a CLA later only if re-licensing the
  codebase ever becomes necessary.

### 4.2 Is OSS meant to actually run for others? — DECIDED: self-host

- **Decision (2026-09-01):** **self-host** — the public repo must genuinely
  run. This follows from "standalone now, funnel later" (integration-boundary
  note §6): standalone only makes sense if the repo actually runs.
- **Consequence:** OSS docs, a real README, an importable library path (the
  exported harness must import and run standalone — verified: no web imports
  in the 47-test OSS subset), and passing OSS tests are requirements.

### 4.3 Versioning / release mapping — DECIDED: mirrored + source hash

- **Decision (2026-09-01):** mirrored versions — "OSS v0.9.1 == Commercial
  v0.9.1 minus the commercial layer." The export commit records the source
  commit hash (currently a manual step in the topology runbook Phase 2; the
  exporter itself does not yet record it — a future automation nicety), so any
  OSS build is traceable to its Commercial parent.

### 4.4 Recuris feature flag vs. absence — DECIDED: absence in OSS

- **Decision (2026-09-01):** OSS *never* contains the evolution loop — the
  `memory_evolution/` directory is omitted entirely. The "behind a feature
  flag" language applies only inside Commercial.

## 5. Trademark gate — both repos stay private until marks are registered

**Decision (2026-09-01):** nothing goes public until the trademarks for the
open-source and commercial names are registered. The open-source repo
(`gillesmilaire/Kucatoo-Code`, which already exists) therefore **stays
private** and flips public only after registration.

Consequences:

- The repo topology (private `kucatoo-code-commercial` + a downstream
  `Kucatoo-Code` export) can be built and exercised **entirely private** —
  nothing about the trademark gate blocks the mechanical work.
- The MIT license and `NOTICE.md` stay in the tree regardless of visibility;
  visibility is a GitHub setting, not a licensing event.
- The DCO/`CONTRIBUTING.md` work (§4.1) can be deferred until just before the
  public flip, since no external contributors exist while private.
- The "flip public" action is the single gated step; it waits on registration.

### 5.1 One mark, not two

**Decision (2026-09-01):** register **one word mark — `KUCATOO`** — covering
both the open-source and commercial offerings. Trademarks attach to the name
as used in commerce, not to repos; one registration in the right classes
covers both uses (the GitLab/Redis/Supabase open-core pattern).

- **Classes:** 9 (downloadable software) + 42 (SaaS/hosting/platform) + 35
  (business services). A 3-class Canadian filing = $789.14 CAD in government
  fees (2026 schedule: $491.06 first class + $149.04 per additional class).
- **Jurisdictions:** Canada first, then the US (and others only where paying
  customers are).
- **Later sub-marks** (e.g. a distinct commercial product name) can be added
  cheaply if ever needed — not today.
- Publish a short **trademark usage policy** in the public repo at flip time
  (how others may/may not use the name — standard OSS practice).
- **Quebec note:** a registered English mark is exempt from translating the
  mark itself under Bill 96 — registration carries a compliance benefit
  beyond the usual rights.

### 5.2 Filing plan — Canada first, US via priority

**Canada first, then the US within the Paris Convention 6-month priority
window.** Important precision: the window is a **priority right, not
"6 months of US protection"** — it lets the US application claim the Canadian
filing date, but does not retroactively stop US use during the window.

1. **Pre-filing clearance search** (Canada + a US knockout search) — before
   any filing.
2. **File Canada** — `KUCATOO`, classes 9 + 42 + 35. Cost ≈ $789 CAD.
   First examination ≈ 7–8 months; registration ≈ 12–24 months.
3. **Month 4–5: file US** claiming priority under **§44(d)** with basis
   **§1(b) intent-to-use** (§44(d) alone is a priority date, NOT a
   registration basis).
4. **When Canada registers:** amend the US application's basis to **§44(e)**
   (based on the Canadian registration) — skips the US use requirement.
5. **Deferral note:** the month-4–5 US filing defers the US fee but does not
   reduce it; the window's real value is the backdated priority date.

### 5.3 Gate trigger — DECIDED (2026-09-01): test-gated flip

The public flip does **not** wait for registration (12–24 months). The gate
is a sequence of four milestones:

1. **Trademark applications filed** — Canada (then US at month 4–5 with
   §44(d) priority). Filing locks priority; registration later strengthens it.
2. **Commercial live + tested** — deploy the live commercial product and
   test it. (Matches the split doc's original "execute after go-live".)
3. **OSS export installed + tested** — build the OSS repo on GitHub
   (private), pull the install, and test it **locally and on an instance**.
   This is the §4.2 self-host promise made concrete: the export must actually
   run, not just export clean.
4. **Tests satisfied → flip public.** Only then is the visibility toggled.

**Consequence:** the flip is gated on *filed applications + proven installs*,
not on *registrations*. Registration can complete afterwards while the repo
is already public.

## 6. Decision log

| Date | Decision | Status |
|------|----------|--------|
| 2026-08-27 | Split into `Kucatoo-Code` (public MIT) vs `kucatoo-code-commercial` (private) | decided (split doc) |
| 2026-09-01 | Two-sentence value proposition + additive-only invariant | decided (this note) |
| 2026-09-01 | CLA vs DCO → **DCO-only** (§4.1) | decided |
| 2026-09-01 | OSS self-host vs mirror → **self-host** (§4.2) | decided |
| 2026-09-01 | Versioning → **mirrored + source hash** (§4.3) | decided |
| 2026-09-01 | Recuris → **absence in OSS** (§4.4) | decided |
| 2026-09-01 | Both repos **private** until trademarks registered (§5) | decided |
| 2026-09-01 | **One mark `KUCATOO`** (9+42+35), not two (§5.1) | decided |
| 2026-09-01 | Filing plan: Canada first, US §44(d)+§1(b) at month 4–5, later §44(e) (§5.2) | decided |
| 2026-09-01 | Gate trigger: **test-gated flip** — filings + commercial tested + OSS install tested (§5.3) | decided |
