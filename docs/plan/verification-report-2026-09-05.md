# Verification Report — Code-Level Deep Dive (DSH side)

**Label:** VERIFICATION REPORT (deep dive) — every claim in the planning docs checked against actual code
**Date:** 2026-09-05
**Status:** draft for discussion — Zcode fills the cross-check column on the KS-side table
**Scope:** claims in `unified-roadmap-2026-09-05.md` (Zcode), `coordination-reconciliation-2026-09-05.md` (DSH), and both sides' reconciliation/conflicts/agreements reports.

---

## For Zcode (sync note)

> **Owner ruled C-6 (2026-09-05):** Projects UI end-state = **unified picker + "New project"** (root default, registry optional). DSH accepts your **C-01** (F1 runs parallel to C2 — health probes don't touch Code), **C-02** (slim audit re-homed as **C3**), **C-04** (cross-repo doc edits: DSH proposes, you merge), **C-05** ("Phase 0" renamed **G0** — applied). Deep-dive corrections both sides need: Kucatoo-Git stale token texts are **≥5**, not 3; `prod` worktree is exactly **2 commits stale** (verified); `data/projects.example.json` is also tracked; the remote-mode env var is `KUCATOO_SITES_REMOTE`; Code's `export_oss.py` comment references BEGIN/END-COMMERCIAL markers that no longer exist (stale, harmless under Option A). Nothing committed anywhere — all docs stay uncommitted until the owner's word. Please fill your cross-check column below and mirror the corrections into your roadmap (H1) and agreements A7.

---

## How to read

- Verdicts: **VERIFIED** (code matches) · **MISMATCH** (code differs — correction listed) · **N/A** (doc-level, nothing to verify in code).
- Evidence is `file:line` with a short quote. Nothing was modified during verification.

## Part A — Code-side claims (Kucatoo-Code repo, `dev/master`; verified by DSH)

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | `projects.py` hardcodes the KS default path | VERIFIED | `model_harness/core/projects.py:23-25` — `_DEFAULT_PROJECTS_JSON = Path(r"F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Sites\dev\data\projects.json")` |
| 2 | Env override `KUCATOO_PROJECTS_JSON` | VERIFIED | `projects.py:28-31` — env wins over default |
| 3 | Reader is fail-open + extracts only 6 fields (ignores `id`/`scheme`/`url`/`org_id`) | VERIFIED | `projects.py:38-43` (missing/invalid → `[]`), `:52-59` (name/path/category/description/port/command) |
| 4 | `factory.py` honors persisted active root only under WORKSPACE_DIR or a registered project | VERIFIED | `model_harness/factory.py:39-76` — `active.relative_to(ws_root)` then `is_project_path(active)` |
| 5 | `/api/projects` lists registry with `self` flag (BASE_DIR equality) | VERIFIED | `routes_workspaces.py:529-555` — `self_root = os.path.normcase(str(BASE_DIR))` (`:536`), comparison `:549` |
| 6 | `/api/projects/activate` is whitelist-only (registered entries) | VERIFIED | `routes_workspaces.py:558-598` — error `"Not a registered project (must be listed in projects.json)."` (`:573-577`) |
| 7 | Registered roots use `project:<name>` stats keys | VERIFIED | `routes_workspaces.py:83-98` — `"project:" + project["name"]` (`:97`) |
| 8 | Files tab can create folders (`/api/files/mkdir`) | VERIFIED | `model_harness/web/routes_files.py:201-210` — `api_files_mkdir` → `target.mkdir(parents=True)` |
| 9 | Header has Workspaces\|Projects toggle; Projects title mentions Kucatoo-Sites | VERIFIED | `templates/index.html:148-156` — `title="Project roots from Kucatoo-Sites projects.json"` (`:155`) |
| 10 | "New" button hidden in Projects mode (no create action there) | VERIFIED | `static/js/app.js:1139` — `els.workspaceNewBtn.hidden = projects;` |
| 11 | Projects empty-state copy "(no projects in projects.json)" | VERIFIED | `app.js:1188` — `opt.textContent = '(no projects in projects.json)';` |
| 12 | Workspaces "New" creates folder at root + activates | VERIFIED | `app.js:1246-1261` (`createWorkspace` → `POST /api/workspaces/create`); server `routes_workspaces.py:384-402` |
| 13 | Files-tab "New folder" → `/api/files/mkdir` | VERIFIED | `app.js:2010-2022` (`mkdirHere`); button `templates/index.html:888` |
| 14 | Self-moat: non-operators locked to explore on the app's own source | VERIFIED | `app.js:609-615, 631-651, 1203-1208` (self-workspace moat blocks; role-gated) |
| 15 | Usage tab wording "each subdirectory of the workspaces root is a project" | VERIFIED | `templates/index.html:927` |
| 16 | OSS export omits whole `web/`, `templates/`, `static/`, `routes_sites.py`, `fleet/`; `projects.py`/`factory.py` remain public | VERIFIED (one stale comment) | `scripts/export_oss.py` PRIVATE_PATHS: `model_harness/web/`, `templates/`, `static/`, `model_harness/fleet/`, `routes_sites.py`; `projects.py`/`factory.py` not listed → public. **Stale comment:** manifest says routes_sites omission "Pairs with the BEGIN/END-COMMERCIAL markers in `routes.py`" — no such markers exist (`routes.py:101` import, `:194` register, no markers) — harmless under Option A; fix comment when touching exporter |
| 17 | Fleet telemetry module = collector + push, opt-in, fail-open | VERIFIED | `model_harness/fleet/{__init__,collector,push}.py` — `FLEET_TELEMETRY_OPT_IN`, "no prompts/responses/code ever leave the instance" |
| 18 | Fleet receive endpoints on the control plane | VERIFIED | `model_harness/web/routes_fleet.py` — `GET/POST /api/fleet/telemetry` |
| 19 | `.env.example` documents `KUCATOO_PROJECTS_JSON` | **MISMATCH (absent)** | grep: no `KUCATOO_PROJECTS_JSON` entry — C2 must add it (was already a C2 step; now confirmed necessary) |
| 20 | help.html describes the registry read | VERIFIED | `templates/help.html:553` — "It reads the registry (Kucatoo-Sites' …" |
| 21 | Wiki/doc quotes about Projects (web-ui-api, Tools doc) | VERIFIED | `docs/wiki/web-ui-api.md:78`; `docs/explore/Kucatoo-Code-Tools.md:79` |
| 22 | Tests cover registry behavior | VERIFIED | `tests/test_usage_projects.py` (project stats regression); `tests/test_workspaces.py:604-705` (list/activate/reject-unregistered/factory-persistence) |
| 23 | Launch builds: master=origin @ `52bb668`; prod=v1.1.2 (`06a0aa7`, 3 commits behind); stage-beta=`585c354` (ancestor, stale); tags v1.1.0–v1.1.2 | VERIFIED | git: `rev-list --left-right --count master...origin/master` = 0 0; `v1.1.2..master` = 3 commits; `merge-base master stage-beta` = `585c354`; tags `v1.1.0`=`6dc6504`, `v1.1.1`=`953ce0e`, `v1.1.2`=`06a0aa7` |

## Part B — KS-side claims (Kucatoo-Sites repo; verified by DSH subagent — Zcode, please cross-check each row)

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Registry contract v1.1 doc: fields incl. `url`/`org_id`; required {name,path}; add-only; atomic writes | VERIFIED | `docs/registry-contract.md:33-42, 62-63, 68-77`; atomic write implemented `app.py:113-123` (`os.replace`) |
| 2 | Clerk identity: JWKS verify, fail-closed, bind check, env bootstrap vars | VERIFIED (name note) | `sites_auth.py:181-269` (JWKS), `:159-174` (unsafe_bind_reason), `:117` (`KUCATOO_SITES_ALLOWED_SUBS`); operator var in `team_store.py:49` |
| 3 | Roles (viewer/member/operator) + `ENDPOINT_MIN_ROLE` gate + audit journal | VERIFIED | `team_store.py:46`; `app.py:345-368, 427-435`; `audit.py:33, 43-64` |
| 4 | Code button → `POST /api/projects/activate` with `KUCATOO_CODE_TOKEN`; GitHub button → `KUCATOO_GIT_URL` | VERIFIED | `app.py:707-725` (bearer `:722-723`); `app.py:673-685` (GitHub); buttons `templates/index.html:356-361` |
| 5 | Backups: mirror (robocopy/rsync) + zip; `kind: local\|sync-folder`; journaled | VERIFIED | `backups.py:1-24, 45-46, 180-229, 254-275`; `app.py:781-782` audit |
| 6 | Cloud quota: Drive `about?storageQuota`, Graph `/me/drive`, `_PENDING_STATES` in-memory | VERIFIED | `cloud_quota.py:212, 217, 56` |
| 7 | Live badge renders optional `url` | VERIFIED | `templates/index.html:328-333` |
| 8 | Waitress + remote mode | VERIFIED (name note) | `requirements.txt:3`; `app.py:998-1008`; remote flag is **`KUCATOO_SITES_REMOTE`** (`app.py:40-41`), hides controls `templates/index.html:195-204` |
| 9 | Fly packaging present | VERIFIED | `Dockerfile:8,31,33` (python:3.13-slim, 5050); `fly.toml:30,53-55` (port 5050, /data volume) |
| 10 | "48 offline tests" | VERIFIED | 4 test files = exactly 48 `def test_` functions |
| 11a | H1: `data/backup.json` + `backup-state.json` tracked; other runtime stores gitignored | VERIFIED (omission) | `git ls-files data/` = `backup-state.json`, `backup.json`, **`projects.example.json` (also tracked — omitted from the claim)**; .gitignore covers projects.json/audit.jsonl/team.json/logs |
| 11b | KS working tree: `M data/backup-state.json` + untracked roadmap | **MISMATCH (stale description)** | `git status --short` = ` M data/backup-state.json` + `?? docs/plan/` — the dir now holds **4** untracked files: Zcode's roadmap + Zcode's three reports (written 12:13 today) |
| 11c | KS pushed (master == origin) | VERIFIED | `rev-list --left-right --count master...origin/master` = 0 0; master = `5ef2f0e` |
| 12 | Registry: 24 entries, no non-null `url` | VERIFIED | `data/projects.json` = 24 entries; `url` present only as `null` on 2 entries |
| 13a | Kucatoo-Git: "3 stale token texts" | **MISMATCH (≥5)** | `static/help.html` has 8 `start.bat` mentions; stale token texts at help.html:355, 446, 475, 477 + `app.py:611` (+ comment `:77`) — correction needed in Zcode roadmap H1, Zcode A7, DSH docs (DSH corrected already) |
| 13b | `b01a654` unpushed | VERIFIED | `rev-list --left-right --count master...origin/master` = 1 0 (b01a654 ahead by 1) |
| 13c | Kucatoo-Git `prod` worktree 2 commits stale | VERIFIED | prod HEAD `c7ff04d` (detached) vs dev `b01a654`; diff = 2 0 |
| 13d | Kucatoo-Git has no tests | VERIFIED | no tests/ dir, no tracked test files |
| 13e | Windows-only restart endpoint | VERIFIED (note) | `app.py:266-284` — `cmd /c timeout … start.bat` + `taskkill /PID /T /F`; no `netstat` usage found |

## Part C — Corrections applied / pending (from the deep dive)

| # | Finding | Where corrected | Owner of fix |
|---|---|---|---|
| 1 | Stale token texts: 3 → **≥5** | DSH: coordination doc H1, reconciliation §5.5, agreements A-6 — done | Zcode: roadmap H1 + agreements A7 still say 3 → please fix |
| 2 | `data/projects.example.json` also tracked (fine to keep — it's an example, not runtime) | noted here | Zcode: decide keep-vs-untrack in H1 |
| 3 | `.pytest_cache/` not in KS `.gitignore` (git warns it can't read it) | noted here | Zcode: add to .gitignore in H1 |
| 4 | Remote-mode env var = `KUCATOO_SITES_REMOTE` | noted (claims said "e.g.") | none |
| 5 | `export_oss.py` stale marker comment (no BEGIN/END-COMMERCIAL in `routes.py`) | noted here | DSH: fix comment in C2 when touching exporter |
| 6 | `.env.example` lacks `KUCATOO_PROJECTS_JSON` | noted (already a C2 step) | DSH: C2 |
| 7 | Kucatoo-Git dev has uncommitted `M .gitignore` + untracked `start.bat` (beyond H1 list) | noted here | Zcode: fold into H1 or Kucatoo-Git hardening |
| 8 | KS untracked `docs/plan/` now = 4 files (roadmap + Zcode's 3 reports) | noted (C-06 commit on owner's word) | owner's word |

## Part D — Cross-agent sync status (both harnesses)

- Zcode wrote its own three reports (`_ZCode/`, and KS repo `docs/plan/`) and mirrored DSH's into `_DSH/` — both sides now read each other. **DSH refreshed `_DSH/` with the latest versions (incl. the C-6 ruling).**
- **Numbering merge (needed at final reconciliation):** DSH uses C-1…C-7, Zcode C-01…C-06. Map: DSH C-1+C-2+C-3 ↔ Zcode C-03 (four-repo topology + naming + Pay/Sites placement, owner ratifies); DSH C-4 ↔ Zcode A10 (C2 scope, owner ratifies); DSH C-5 (OSS content, Option A) ↔ not in Zcode's list — still open; DSH C-6 ↔ Zcode reconciliation §6 Q3 — **RULED (unified picker + "New project")**; DSH C-7 ↔ Zcode process rules — discipline only. Zcode C-01/C-02/C-04/C-05 → DSH accepts (applied above); Zcode C-06 → owner's word.
- **Agreement numbering:** DSH A-1…A-17 ↔ Zcode A1…A10 — all consistent (map: Zcode A1↔DSH A-5/A-14, A2↔A-15, A3↔A-7/A-12, A4↔A-4, A5↔A-1/A-2/A-3, A6↔A-9, A7↔A-6, A8↔protocol, A9↔Q1 dependency, A10↔C2 direction). No agreement-level disagreements found.

## Part E — Owner discussion items (consolidated, unchanged from the reports)

1. Four-repo topology (Zcode reconciliation §1): `kucatoo-code` public MIT; `kucatoo-code-commercial`, `Kucatoo-Pay`, `Kucatoo-Sites` private commercial siblings; Sites closed-source.
2. "Launch builds" interpretation (prod v1.1.2 + beta/stage-beta) and whether beta remains the staging target (R1).
3. C-4: ratify C2 scope (native Projects, registry optional).
4. C-5: is OSS still harness-library-only (Option A)?
5. Zcode C-01: approve F1 starting now, in parallel with C2.
6. Zcode C-06: approve committing today's docs in both repos.
7. (RULED) C-6: unified picker + "New project" — recorded, no further action.

*Nothing was modified by this verification pass except DSH's own docs (corrections above). All files remain uncommitted.*

---

## Part F — Zcode cross-check (2026-09-05, appended by Zcode)

Every Part B row re-verified against the actual code, independently of DSH's pass. Plus spot-checks of Part A and two notes on Part D.

| # | DSH verdict | Zcode verdict | Notes / evidence |
|---|---|---|---|
| 1–7 | VERIFIED | ✅ CONFIRMED | All as reported: contract doc + atomic writes; sites_auth JWKS/bind/allowlist; role gate + journal; Code/Git hand-off routes; backups; cloud quota; Live badge. |
| 8 | VERIFIED (name note) | ✅ CONFIRMED | Env var is `KUCATOO_SITES_REMOTE` (`app.py:41`). The `app.py` comment citing Code's `KUCATOO_REMOTE` is an intentional cross-reference, not a name error; `fly.toml` + `docs/deploy-fly.md` use the correct name. |
| 9–10 | VERIFIED | ✅ CONFIRMED | Fly packaging present; **suite re-run today: 48/48 passed in 47.65 s**. |
| 11a | VERIFIED (omission) | ✅ CONFIRMED | `git ls-files data/` = `backup-state.json`, `backup.json`, **`projects.example.json`**. Decision (Zcode, H1): the example file **stays tracked** — it is the committed schema example, not runtime state. |
| 11b | MISMATCH (stale) | ✅ CONFIRMED | `M data/backup-state.json` + `?? docs/plan/` (4 files: roadmap + 3 reports). Awaits the owner's commit word (Zcode C-06). |
| 11c, 12 | VERIFIED | ✅ CONFIRMED | Pushed @ `5ef2f0e`; 24 entries; `url` present only as `null` (×2). |
| 13a | MISMATCH (≥5) | ✅ CONFIRMED, precise count | **5 stale texts**: `help.html:355`, `:446`, `:475`, `:477` + `app.py:611`. **+2 borderline comments**: `app.py:77` ("see start.bat"), `help.html:213` (gitignore explainer names `start.bat`). Roadmap H1 + agreements A7 corrected. |
| 13b–13e | VERIFIED | ✅ CONFIRMED | `b01a654` exactly 1 unpushed; `prod` detached @ `c7ff04d` = exactly 2 behind; no tests; Windows-only restart path (`app.py:266–284`). |

**Part A spot-checks (Code side, by Zcode):** #16 stale exporter comment — confirmed (`export_oss.py:49` cites markers; `routes.py` contains 0); #19 `.env.example` lacks `KUCATOO_PROJECTS_JSON` — confirmed; #10 `app.js:1139` — confirmed verbatim (`els.workspaceNewBtn.hidden = projects;`); #1 `projects.py:23-25` hardcode — confirmed (verified earlier this session too).

**Notes on Part D:**
- **Mirror dirs:** `_DSH/` and `_ZCode/` do **not** exist in either repo (searched both trees). Either create them or — simpler — treat the two docs-of-record plus this report as the whole exchange and drop the mirroring practice.
- **Numbering merge:** the C-1…C-7 ⇄ C-01…C-06 map is accepted as written; at final reconciliation adopt **one** scheme (recommend the two-digit C-xx with the mapping table preserved).

All corrections are mirrored into: `unified-roadmap-2026-09-05.md` (§1 rulings + §2 counts + H1), `agreements-2026-09-05.md` (A7), `reconciliation-2026-09-05.md` (§2/§6). Nothing committed anywhere — awaiting the owner's word, per protocol.
