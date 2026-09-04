# Open-Core Split — Kucatoo-Code (public MIT) vs. kucatoo-code-commercial (private)

Status: **PLAN — Option A applied 2026-09-01.**  ·  2026-08-27  ·  **§5 revised 2026-09-01 (Option A)**  ·  **both repos private until trademarks registered (principles §5)**

## 1. Decision summary

1. **Recuris lives in the private repo only.** Apache-2.0 permits use in
   proprietary software (no copyleft); the evolved coding memories + the
   evolution loop are the commercial moat.
2. **The private repo is the source of truth.** The public MIT repo is a
   *generated export* of the generic-harness subset, not an independent fork.
   This inverts fork-drift: private is upstream, public follows.
3. **Split line:** generic harness primitives → public; hosting/billing/
   provisioning + memory-evolution loop + evolved packages → private.
4. **Option A (2026-09-01):** the entire `model_harness/web/` app is
   commercial, not just its fly/hosting/billing blueprints. The web request
   lifecycle (auth → query → streaming → status → pages → settings) imports the
   billing/client/subscriber/guest stores at module load, so there is no
   clean stub seam inside `web/`. The public surface is the generic harness
   *primitives* below `web/`; the web app ships private. Extracting the
   commercial stores behind pluggable seams to reopen the web app publicly is
   a later roadmap item, not this export.

## 2. The three repos

| Repo | Visibility | License | Contents |
|---|---|---|---|
| `Kucatoo-Code` | **private until trademark, then public** | MIT | generic harness primitives (agents, mesh, core, memory, skills, skilldag, tools, mcp, lsp, guards, validation, evals, workflow, teams, domains, user_profiles, audio) — **no web app** (Option A) |
| `kucatoo-code-commercial` | **private** | proprietary | control plane = full harness + the web app + hosting/billing + Recuris |
| `Kucatoo-Pay` | private (existing) | proprietary | the hub (FastAPI / Stripe) — already separate |

`kucatoo-code-commercial` is the fork of today's `master`, made private. The
public `Kucatoo-Code` becomes a downstream build of it.

## 3. Topology

```mermaid
flowchart TB
    subgraph PRIV["🔒 kucatoo-code-commercial — PRIVATE (source of truth)"]
        direction TB
        H1["model_harness/ — full harness<br/>agents · mesh · core · memory · skills<br/>skilldag · tools · mcp · lsp · guards · validation<br/>evals · workflow · teams · domains · user_profiles · audio"]
        H2["web/ commercial layer<br/>routes_fly · fly_client · aliyun_dns · hosting_tiers<br/>subscriber_limits · clients · clerk_admin · billing · egress"]
        H3["memory_evolution/ — Recuris port<br/>evolution loop · meta-agent · gate · evolved packages"]
        H4["fly.toml · docker-build · deploy · stripe scripts"]
        H5["docs/plan/ · strategy MDs"]
        H6[".env · certs · keys (gitignored)"]
    end

    subgraph PUB["📦 Kucatoo-Code — PRIVATE-until-trademark, then PUBLIC (MIT)"]
        direction TB
        O1["model_harness/ — generic harness primitives<br/>agents · mesh · core · memory · skills<br/>skilldag · tools · mcp · lsp · guards · validation<br/>evals · workflow · teams · domains · user_profiles · audio"]
        O2["NO web/ app (Option A) — the web layer is commercial"]
        O3["tests/ — OSS subset (47 files, no web imports)"]
        O4["root docs — LICENSE · README · CONTRIBUTING · SECURITY"]
    end

    PRIV -->|"export_oss.py<br/>(omit · stub · strip-markers · secrets-guard)"| PUB
```

## 4. Export pipeline

```mermaid
flowchart LR
    SRC["private tree"] --> SCAN["secrets guard<br/>(.env · *.pem · key patterns)"]
    SCAN --> F["path filter"]
    F -->|omit| DROP["drop (deploy · docs · Recuris · state)"]
    F -->|stub| STUB["replace with commercial-only stub"]
    F -->|strip| STRIP["remove BEGIN/END-COMMERCIAL blocks"]
    F -->|keep| KEEP["copy as-is"]
    DROP & STUB & STRIP & KEEP --> DEST["public working tree"]
    DEST --> PUSH["force-push → gillesmilaire/Kucatoo-Code"]
```

## 5. What moves where (concrete)

### 5.1 → PRIVATE (omit from public export)

**Commercial web layer** — the whole `model_harness/web/` directory is **omitted
wholesale** under Option A (see §5.2a). The original per-module stub list is
superseded; it is retained below only as the inventory of what the web layer
contains:

```
model_harness/web/aliyun_dns.py        fly_client.py        clients.py
model_harness/web/hosting_tiers.py     subscriber_limits.py query_gates.py
model_harness/web/permissions.py       egress.py            guests.py
model_harness/web/routes_fly.py        routes_hosting.py    routes_billing.py
model_harness/web/pay_hub.py           clerk_admin.py       auth_clerk.py
model_harness/web/routes_sites.py      routes_drive.py      app.py
model_harness/web/routes.py            ... (55 files total)
```

**Recuris / memory evolution** (the moat):

```
model_harness/memory_evolution/   # the port (evolution loop, meta-agent, gate)
skill_memories/                   # evolved coding packages (proprietary data)
```

**Deployment / ops:**

```
fly.toml            docker-build.bat        docker-build.sh
Dockerfile          run_webapp.py           start.bat / start.sh
console.bat         server_manager.py       _patch_hub.py
scripts/            (whole dir — includes env_secrets.json + *_token.txt)
model_harness/fleet/                        .kucatoo_deadends.jsonl
```

**Commercial strategy / roadmap docs:**

```
docs/plan/          docs/wiki/ (whole)       docs/analysis/      docs/costs/
docs/explore/       docs/benchmarks.md       docs/Kucatoo-AI-Emails.txt
docs/voice-commands-*                       Plan-1.md           Plan-1k.md
Plan-Context-And-Server-Controls.md         Current-State-App.md
App-Review-v1.md    Agentic-sdlc.MD         AGENTS.md           MCP-Arc.md
PROJECT_RULES.md    SkillDAG-Refactored-Integration-Report.md
Kucatoo-History.png
```

**Web-app assets** (Option A — served only by the commercial web app):

```
templates/          static/
```

**Commercial tests** (56 files with top-level `model_harness.web` imports —
fail to import once `web/` is omitted; stay private):

```
tests/test_billing.py  tests/test_fly_*.py  tests/test_hosting_*.py
tests/test_sites_routes.py  tests/test_guest_tokens.py  tests/test_drive_backup.py
... (full list is in scripts/export_oss.py PRIVATE_PATHS)
```

**Runtime state + secrets (belt-and-braces, already gitignored):**

```
.env   certs/   backups/   data/   logs/   workspace/   uploads/
guests/   reports/   schedules/   eval_results/   guidance-library/   audio/
images/
```

### 5.2 → PUBLIC (stays, MIT) — revised 2026-09-01 (Option A)

- `model_harness/{agents, mesh, core, memory, skills, skilldag, tools, mcp,
  lsp, guards, validation, evals, workflow, teams, domains, user_profiles,
  audio}` — the generic harness primitives. **`model_harness/web/` is NOT in
  this set** (see §5.2a below).
- `model_harness/factory.py`, `model_harness/feature_flags.py`,
  `model_harness/__init__.py` — public harness entry points (no web coupling).
- `config/`, `examples/` — model profiles + skill/tool example payloads.
- `tests/` — the OSS subset: 47 files, none importing `model_harness.web`.
- Root docs: `LICENSE`, `README.md`, `CONTRIBUTING.md`, `SECURITY.md`
  (the `docs/` directory itself is entirely private — plan/wiki/analysis/
  costs/explore all commercial or review-pending).
- `requirements*.txt`, `pytest.ini`, `.env.example` (commercial blocks
  marker-stripped). **No `Dockerfile`** (it builds the commercial web image);
  **no `pyproject.toml`** (does not exist in this repo).

### 5.2a → `model_harness/web/` (whole app) — PRIVATE (Option A)

Previously this section listed a "web core app" as public. That proved
mechanically unsound: the request lifecycle (auth → query → streaming →
status → pages → settings) imports `clients`, `subscriber_limits`,
`query_gates`, `hosting_tiers`, `guests`, `pay_hub`, `auth_clerk` at module
load. There is no clean seam inside `web/`. Under Option A the whole
`model_harness/web/` directory (including `app.py`, `routes*.py`,
`query_stream.py`, `streaming.py`, `direct_chat.py`, `auth.py`,
`auth_google.py`, `sessions.py`, `runtime.py`, `session_log.py`,
`agent_runs.py`, `memory_proposals.py`, `voice_ws_server.py`, and the
commercial stores above) is **omitted from the public export**.

The one cross-layer exception: `model_harness/workflow/loop_runner.py`
lazily imports `_loop_status_cards` from `web/routes_scheduler.py`. It is a
deferred import (inside a function), so the public harness library still
imports; the autopilot status-card path is the single runtime gap to close in
the seam-refactor roadmap.

### 5.3 The seam (mixed files → markers) — revised 2026-09-01 (Option A)

With `model_harness/web/` and `templates/`+`static/` omitted wholesale, the
only remaining mixed file is:

| File | What gets marked | Status |
|---|---|---|
| `.env.example` | the whole web-server/hosting/billing region (sections 5–5c: Clerk, trial limits, subscriber caps, bandwidth, Google/Drive, Fly.io, Pay Hub, Stripe) — keep only the OSS provider/tool keys, file locations, and logging | **DONE 2026-09-01** (markers added; export verifies clean) |

`model_harness/core/config.py` (provider registry) **stays public** — it is the
model catalog, not the commercial surface.

## 6. `scripts/export_oss.py` (the filter)

Stdlib-only. Manifest-driven, three rules + a secrets guard:

- **`PRIVATE_PATHS`** — omit entirely (deploy, docs, Recuris, web app, fleet,
  web assets, commercial tests, secrets, state). This is the primary rule
  under Option A — everything commercial is omitted, not stubbed.
- **`COMMERCIAL_MODULES`** — vestigial under Option A (0 modules stubbed in
  the current export). Retained as a safety net: a `__getattr__`-raising stub
  so any dangling OSS import fails loudly at attribute access, not at import
  time.
- **`STRIP_MARKERS`** — remove `# BEGIN/END-COMMERCIAL` and
  `<!-- BEGIN/END-COMMERCIAL -->` blocks (used by `.env.example`).
- **Secrets guard** — fail on `.env`, `*.pem`, `*.key`, private-key banners,
  `ALIBABA_ACCESS_KEY_SECRET=`, `sk_live_`, `AKIA…`, etc.

Modes: `--dest <dir>` (export), `--list` (show the plan), `--check`
(fail on secrets). The destination is a fresh tree; force-push it to the
public repo. Verified clean 2026-09-01: 1493 paths omitted, 0 stubs, 1 file
stripped, secrets clean, 47-test OSS subset with no web imports.

## 7. Runbook

1. **Freeze the manifest** — **DONE 2026-09-01.** `PRIVATE_PATHS` finalized;
   remaining per-file REVIEW candidates: `MCP-Arc.md`, `AGENTS.md`,
   `docs/benchmarks.md`, `images/`, `model_harness/fleet/` (default private).
2. **Create the private repo** — `kucatoo-code-commercial`, private; repoint
   `dev`/`prod` at it. (See `two-repo-topology-runbook-2026-09-01.md`.)
3. **Annotate seams** — **DONE for `.env.example`** (the only remaining mixed
   file under Option A). `app.py`/`__init__.py`/templates seams were removed
   with the web app.
4. **Add Recuris** (per `recuris-integration` plan) under
   `model_harness/memory_evolution/`, behind a feature flag (commercial only).
5. **Run the exporter** — `export_oss.py --check` then `--dest` (done locally
   2026-09-01; repeat on each release).
6. **Push OSS** — force-push the export to `gillesmilaire/Kucatoo-Code`
   (**private** until trademarks registered; flip visibility after).
7. **Cadence** — private is upstream; re-export on each release. Never commit
   to the public repo directly.

## 8. Compliance notes

- **Core = MIT** (© 2026 Gilles Milaire). No copyleft; proprietary derivative
  on top is fine.
- **Recuris = Apache-2.0** (© 2026 The Recuris Authors). Keep `LICENSE` +
  `THIRD_PARTY_NOTICES.md` and mark any modified ported files (`gates.py`,
  card format, `spi.py`) per §4. Attribution lives in the **private** repo
  (Recuris code never ships publicly).
- **Never** pull in `skillflow` (SkillFlow upstream has *no license* → all
  rights reserved). Irrelevant to the coding port; do not vendor it.
- The **evolved coding Skill Memory packages are proprietary data** — they are
  the output of your meta-agent spend and must never be exported.
