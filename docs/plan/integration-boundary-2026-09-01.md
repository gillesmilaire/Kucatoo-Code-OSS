# Integration Boundary — Kucatoo-Sites ⇄ Kucatoo-Code

Status: **DECIDED — companion to open-core-split-2026-08-27.md and
open-core-principles-2026-09-01.md.**  ·  2026-09-01

Captures where the two apps sit relative to the public/private line, and the
decisions made about the seam between them.

## 1. Positions on the public/private line

| Asset | Position | Basis |
|---|---|---|
| **Kucatoo-Sites** | **public (MIT), self-hostable** — private until trademarks registered | lightweight on-ramp; no billing/provisioning/Recuris; the natural public entry point |
| `model_harness/web/routes_sites.py` (Code's Sites console tab) | **private commercial** — subsumed by Option A (whole `web/` is private) | run-control + worktree promotion = control plane, not generic harness |
| **Registry contract** (`projects.json` schema) | **public format; private behaviors** | the seam both apps read; the *file format* must stay public so the MIT harness can consume it, while the commercial behaviors behind it stay private |
| Registry writer authority | **decided** (see §4) | public: Sites writes; private commercial: Code owns, Sites edits via Code |

## 2. Making `routes_sites.py` private — SUPERSEDED by Option A (2026-09-01)

The steps below were the per-module plan. Option A (whole `model_harness/web/`
omitted from the export) makes them unnecessary: the exporter manifest already
excludes `web/` wholesale, so no per-file markers or test moves are needed for
the split. Retained here as the plan for a future web-seam refactor:

1. Add `model_harness/web/routes_sites.py` to the private manifest (omit or stub).
2. Wrap the `import routes_sites` + `app.register_blueprint(routes_sites.bp)`
   lines in `model_harness/web/routes.py` with `# BEGIN-COMMERCIAL` /
   `# END-COMMERCIAL` so the public build never references it.
3. Move `tests/test_sites_routes.py` private.
4. Add `routes.py` to the split doc's seam table (§5.3), which currently lists
   `app.py` but not `routes.py`.

## 3. "Unfinished integration stays private" — as a test, not a phrase

A Sites feature ships public iff it is **(a) DONE, (b) self-hostable
standalone, and (c) does not hard-depend on the commercial Code.**

Under that test, the integration pieces fall out as:

**Already public-shippable (DONE in `integration-plan.md`):**
- Code button (`POST /api/projects/activate`) — see §6 (decided: standalone now)
- `url` field (registry v1.1) — Live badge
- Fleet backups (`backups.py`) and Backups panel
- Cloud quota (`cloud_quota.py`)

**Stays private (not finished):**
- Phase 4 registry path fix — blocked on Code
- Phase 5 Clerk Organizations — on hold
- Phase 6 suite packaging (proxy / installer) — not started
- Phase 3 TLS reverse proxy — not deployed

## 4. Registry contract — public format, split by field

The registry is the one object read by both a public consumer (MIT harness
`projects.py`) and a private consumer (commercial `routes_sites.py`). So the
contract needs an explicit field split:

| Field | Position |
|---|---|
| `id`, `name`, `path`, `port`, `description`, `category`, `command`, `scheme`, `url` | **public** |
| `org_id` | **private (reserved)** — never documented as a public field |

Mechanically this is already safe (v1.1 "add-only, readers ignore unknown");
this note makes the *intent* explicit so a future edit cannot leak a commercial
field into the public contract.

**Decision (2026-09-01):** the writer is determined by where the registry lives
and which process owns its atomic writes, so it differs by deployment:

- **Public / self-hosted:** Sites stays the writer — it is where a human
  adds/edits cards on their own machine; the registry lives in Sites' `data/`.
- **Private commercial:** Code owns the registry (it lives on the Code VM,
  `/data/workspace/projects.json`); Sites submits edits *through* Code's API.

`registry-contract.md` §1 should state this as: *"default writer = Sites
(self-hosted); commercial deployments override so Code owns the file."*

## 5. Authority model

**Code is the real system; Kucatoo-Sites is a thin add-on on top.** Two control
surfaces exist today (Sites start/stop + supervisor; Code's `routes_sites.py`
start/stop + promotion). With the whole `web/` private under Option A, the
public story is clean: **Sites drives the local fleet; Code owns
staging/promotion and provisioning.** The registry-writer split is recorded in
§4.

## 6. Funnel vs. standalone — DECIDED: standalone now, funnel later

**Decision (2026-09-01):** ship public Sites **self-hostable and standalone**
first — the Code button (if present) targets the user's own self-hosted MIT
harness, never the commercial product. **Later**, when the commercial product
and its sign-up flow are real, add a hosted "Try Kucatoo-Code" link as an
*additive* feature (funnel), not a rewrite.

Consequences:
- Public Sites ships with no coupling to commercial revenue today.
- The commercial hand-off stays private as a *staging* rule until it can
  cleanly target the paid product; then it flips public as a hosted link.
- Resolves the open-core principles §4.2 question to **self-host** (not
  mirror): standalone only makes sense if the public repo actually runs.
- Public Sites + public MIT harness become a coherent *pair*: "run both
  locally, self-hosted."

## 7. Separate in private commercial — decided

**Decision (2026-09-01):** keep Kucatoo-Sites and Kucatoo-Code as **separate
codebases and separate processes in the private commercial deployment too.**
Separation is not an artifact of the public/private split.

- **Blast radius** — Sites is a process-control endpoint (starts/stops
  arbitrary commands); it must not share a process with the harness it controls.
- **Release cadence** — dashboard and harness iterate on different rhythms;
  merging couples them for no feature gain.
- **Clean export** — Sites is public; merging them in private would create a
  monolith the exporter must re-split every time, reintroducing fork-drift.

"Combining" is **delivery only** (Phase 6): both apps on one customer VM behind
one reverse proxy, one shared Clerk identity — not one monolith.

**Team management lives in Sites (option C):** Sites is the team/console UI
(Team panel, roles, audit); Code stays a mostly-headless harness that reads
`org_id`/role from the JWT and enforces fail-closed. Team membership lives in
the Clerk identity layer, not in either process, so this requires **no**
process merge. Separation is *more* conducive here: the team UI can ship to
public Sites without touching Code's release.

**Instance size is a non-issue** — the heavy parts (agent runtime, model calls,
memory) are in Code regardless; a second small WSGI process is negligible on any
fly instance. The reasons to keep separate are blast radius, release cadence,
and export cleanliness, not RAM.

## 8. Decision log

| Date | Decision | Status |
|------|----------|--------|
| 2026-09-01 | Kucatoo-Sites public (MIT), self-hostable | decided |
| 2026-09-01 | `routes_sites.py` private commercial | decided (subsumed by Option A — whole `web/` private) |
| 2026-09-01 | Registry contract: public format, private behaviors | decided (field split §4) |
| 2026-09-01 | Authority model: Code real, Sites add-on | decided |
| 2026-09-01 | Funnel vs. standalone: **standalone now, funnel later** | decided (§6) |
| 2026-09-01 | Registry writer: public = Sites, private = Code owns | decided (§4) |
| 2026-09-01 | Keep separate in private commercial; team UI in Sites | decided (§7) |
| 2026-09-01 | Sites public flip also gated on trademark registration | decided (principles §5) |
