# Coordination & Reconciliation — Kucatoo-Code ⇄ Kucatoo-Sites (DSH ⇄ Zcode)

**Label:** DSH doc-of-record companion to `Kucatoo-Sites/dev/docs/plan/unified-roadmap-2026-09-05.md`
**Date:** 2026-09-05
**Status:** reconciliation draft — pending owner review (companion to Zcode's draft)

Reconciles, from the **Kucatoo-Code repo side**: the launch-build review (dev/master, prod/v1.1.2, beta/stage-beta), Zcode's attribution inventory, and the owner's proposal to decouple the app's "Projects" from Kucatoo-Sites ("New Project", root-directory default). Zcode's `unified-roadmap-2026-09-05.md` remains the roadmap authority for Kucatoo-Sites work; this file records the Code-side findings, the owner-review decisions (once ratified), and the coordination protocol.

---

## 1. Launch-build review (verified 2026-09-05)

| Build | Location / ref | State | Notes |
|---|---|---|---|
| **Dev (source of truth)** | `Kucatoo-Code/dev`, `master` @ `52bb668` (pushed: `master == origin/master`) | Clean | Live dev source per AGENTS.md. Recent work: image-read fix (`00bf991`), KS pre-integrations + OSS export manifest + boundary docs (`abc8354`), agent loop race fix + UX-mode plan (`52bb668`). |
| **Prod (fly deploy source)** | `Kucatoo-Code/prod` worktree, detached @ tag **v1.1.2** = `06a0aa7` (09-01) | Clean | **3 commits behind master** (`00bf991`, `abc8354`, `52bb668`; 61 files, ~5.4k insertions — agent-loop/query code, docs, export manifest, `.env.example`, tests). |
| **Beta (stage)** | `Kucatoo-Code/beta` worktree, `stage-beta` @ `585c354` (08-05) | Clean | **Very stale.** `stage-beta` is an ancestor of master (no unique commits); tree differs massively (749 files / ~91k lines — master evolved through the auth/role/guest era and Sept work). Promotion = fast-forward / re-point, not merge. |
| **Side branches** | `rescue-582a2ed`, `rescue-auth`, `feature-x`, `origin/flyio-new-files` | — | Rescue snapshots of 08-05 auth/fly work; `feature-x` dead (`b3b3499` "initial"). Nothing salvageable — master already contains that history. |
| **Kucatoo-Sites** | `Kucatoo-Sites/dev`, `master` @ `5ef2f0e` (pushed) | Dirty: `M data/backup-state.json`; untracked `docs/plan/unified-roadmap-2026-09-05.md` | Zcode's draft is the untracked file. Fly packaging present (Dockerfile, fly.toml); nothing deployed yet. Runtime files partially committed (H1). |

**Verdict:** v1.1.2 is the last tagged launch-ready build but predates the Sept 4–5 agent-loop fixes. `stage-beta` needs re-pointing at master if it remains the staging target. Track promotion as **R1** below, gated on an owner smoke test.

---

## 2. Zcode ⇄ DSH reconciliation (attributed inventory, verified)

**Kucatoo-Sites repo** (`github.com/gillesmilaire/Kucatoo-Sites`):

- **Zcode — Phases 0–3:** registry contract v1 doc; Clerk identity (`sites_auth.py`); roles + audit (`team_store.py`, `audit.py`, `ENDPOINT_MIN_ROLE`); waitress/remote-mode/fly packaging (Dockerfile, fly.toml); 48 offline tests; hygiene (atomic registry writes, log rotation, Kucatoo-Git PAT scrub). Commits `95d9061` (Phases 0–2), `659d6ca` (Phase 3).
- **DSH — commit `5ef2f0e` "team and fleet upgrade":** Code button (`POST /api/projects/activate` hand-off), `backups.py`, `cloud_quota.py`, Live badge via `url` field (registry v1.1), Backups panel, `docs/integration-plan.md`, `docs/cloud-quota.md`.

**Kucatoo-Code repo (master):** landing/jobs/app; operator role + feature toggles + provisioning/badge polish; Fleet telemetry (`routes_fleet.py`, `model_harness/fleet/`); API_TOKEN → KUCATOO_API_TOKEN migration; OSS export manifest Option A (whole `web/` private); KS integration-boundary + open-core docs; Sept 4–5 agent-loop work. The `_pre_revert_backup_20260830_182550` at the site root preserves the pre-revert dirty state (fleet/env/landing experiments) folded into `e7f756e` and later.

**Discrepancies:** none found — registry extended add-only; role gates additive; Zcode's "no conflicts" claim holds. Open items are the roadmap's own H1 list plus Code-side C1/C2.

---

## 3. Projects dependency — analysis & advice

### Current mechanics (code-verified)
- `model_harness/core/projects.py` — reads Kucatoo-Sites `data/projects.json`; **default path hardcoded to a Windows KS path** (`F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Sites\dev\data\projects.json`), env override `KUCATOO_PROJECTS_JSON`.
- `model_harness/web/routes_workspaces.py` — `GET /api/projects` (registry list; `self` flag = path equals app's BASE_DIR), `POST /api/projects/activate` (whitelist: must be a registered entry). Stats key `project:<name>` for registered roots.
- `model_harness/factory.py` (`_resolve_workspace_root`, lines 39–76) — honors persisted active root only if under `WORKSPACE_DIR` **or registered as a KS project** (public-core file → ships in the OSS export).
- `templates/index.html` (147–171) + `static/js/app.js` — header **Workspaces | Projects** toggle; Projects mode lists registry entries with **no create action** (`workspaceNewBtn` hidden in Projects mode, `app.js:1139`). Files tab already has **New folder** (`/api/files/mkdir`).
- Registry today: 24 local entries, no `url` values set yet.

**Consequence:** on OSS installs and fresh/sold instances there is no KS → Projects is an empty/dead surface; activation impossible; even the public harness core references a KS default path.

### Recommended direction (owner proposal ratified pending review)
1. **Projects are native to the app** — a project is a top-level directory under the workspace root (matching Usage-tab wording: "each subdirectory of the workspaces root is a project").
2. **"New project"** action creates the folder **at the root by default** and activates it — same safe under-root semantics as the Workspaces "New" flow (`POST /api/workspaces/create`); no new arbitrary-path surface. Files tab keeps in-project folder creation.
3. **Kucatoo-Sites registry becomes an optional add-on:** when `KUCATOO_PROJECTS_JSON` is set and readable (fly deployments point it at `/data/workspace/projects.json`), registered external roots are appended to the list (tagged "registered") and keep whitelist activation — preserves Zcode's Sites→Code Code-button hand-off unchanged.
4. **Remove the KS default from the public core:** `projects.py` default = disabled unless env set → OSS export and any instance never look for a KS path. Absorbs roadmap C1 "projects.py default-path fix."
5. **Self-moat preserved:** `self` detection already compares against BASE_DIR (registry-independent) — keep that wherever a root is resolved.
6. Copy/doc/test updates: index.html titles/tooltips, help.html, wiki (`web-ui-api.md`, `explore/Kucatoo-Code-Tools.md`), `.env.example`, `test_usage_projects.py`, `test_workspaces.py`.

**Owner decision needed:** end-state UI = single unified picker (root folders + optional "Registered" section) + "New project" button (recommended), vs. minimal change of adding the create action to the existing Projects mode.

---

## 4. Team & Fleet integration (discussion agenda)
- **Agent-team protocol** (DSH / Zcode / other brand workbenches): one source-of-truth worktree per repo (AGENTS.md), no directory twins, clean pushed repos, no cross-running servers/venvs, one doc-of-record per decision.
- **Fleet = product fleet** (instances we sell: `coder.kucatoo.ai`, `pay.kucatoo.ai`, interim test instances). **Kucatoo-Sites = fleet console**: F1 fleet health (registry v1.2 `health_url`, probe cache, manager metrics), Q1 LLM quota board (needs Code usage-exposure endpoint — C1), E1 cloud parity, T1 Clerk orgs (hold), S1 suite packaging (deferred).
- **Ordering:** C2 lands before F1/Q1 UI so the console polls a Code whose Projects model is native.

---

## 5. Execution plan (stable IDs — extend Zcode's roadmap, no collisions)

### G0 — Ratify & publish (owner + DSH; renamed from "Phase 0" per Zcode C-05 — Zcode's "Phases 0–3" are shipped work, a different meaning)
Owner reviews this doc and Zcode's `unified-roadmap-2026-09-05.md`; confirm §3 option and launch-build meaning. DSH then appends an "Owner review 2026-09-05" section to Zcode's roadmap file (Zcode merges); this file stays as the Code-side companion.

### H1 — KS housekeeping (Zcode; KS repo)
Untrack + gitignore `data/backup.json`, `data/backup-state.json`; fix the stale Kucatoo-Git token texts (deep dive 2026-09-05: **≥5**, not 3); push `b01a654`; fast-forward **Kucatoo-Git's** `prod` worktree (exactly 2 commits stale); document `_PENDING_STATES` single-process limit; verify PAT rotation (owner).

### C2 — Native Projects decoupling (DSH; Code `dev/master`; Zcode reviews registry-contract impact)
1. `projects.py`: registry disabled unless `KUCATOO_PROJECTS_JSON` set (reader semantics unchanged — contract v1.1 §3 intact).
2. `routes_workspaces.py`: Projects list = root-level folders + registered roots when registry active; root-safe create ("New project"); activate whitelisted for external roots, under-root for folders.
3. `factory.py`: guard `is_project_path` on registry-active state.
4. UI: "New project" action (root default + activate), neutral tooltips, empty-state copy, self-moat intact.
5. Docs: `.env.example`, help.html, wiki; tests extended for no-registry and registry modes; repo suite green; push; leave tree clean.

### R1 — Release pipeline hygiene (owner + DSH; Code repo)
Smoke-test master → tag **v1.1.3** → re-point/fast-forward `stage-beta` → promote prod per Sites-tab worktree flow + `fly deploy` (after owner smoke test only).

### F1 / Q1 — Fleet console (Zcode; KS repo; DSH provides C1 endpoint)
F1 fleet health, then Q1 quota board; Q1 depends on the Code usage-exposure endpoint (C1); cross-repo contract recorded before Q1 starts.

### Verification gates
Green suite, clean status, pushed commit per phase; cross-repo smoke (KS launches, Code button, Projects list/New project); outcome recorded in this doc.

---

## 6. Coordination protocol (with Zcode)
1. One doc-of-record per decision (files above); owner-confirmed.
2. Ownership: Code `dev/master` = DSH; KS repo = Zcode; no commits into the other's repo without the other merging (owner-approved docs excepted).
3. Tags/`stage-*` branches and promotions only by owner/DSH (R1).
4. Anti-race: rebase/pull before committing on the owning repo; never leave uncommitted state overnight; don't touch the other repo's `.pytest_cache`/`.venv` (KS `.pytest_cache` permission warning shows concurrent access — one agent's test run is the other's mystery failure).
5. Attribution: commit trailers / roadmap notes mark DSH vs Zcode work so reconciliation stays cheap.

---

## 7. Open questions (owner)
- "Launch builds" = prod (v1.1.2) + beta (stage-beta) worktrees and release tags — correct?
- Is beta still the intended staging target?
- Projects end-state UI: unified picker + "New project" (recommended) vs. minimal two-mode change?
- Execution split on approval: DSH = G0 + C2 (+ assigned R1 steps); Zcode = H1 + F1/Q1 (with C1 endpoint from DSH)?
