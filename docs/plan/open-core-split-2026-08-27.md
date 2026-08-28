# Open-Core Split — Kucatoo-Code (public MIT) vs. kucatoo-code-commercial (private)

Status: **PLAN — execute after go-live.**  ·  2026-08-27

## 1. Decision summary

1. **Recuris lives in the private repo only.** Apache-2.0 permits use in
   proprietary software (no copyleft); the evolved coding memories + the
   evolution loop are the commercial moat.
2. **The private repo is the source of truth.** The public MIT repo is a
   *generated export* of the generic-harness subset, not an independent fork.
   This inverts fork-drift: private is upstream, public follows.
3. **Split line:** generic harness primitives → public; hosting/billing/
   provisioning + memory-evolution loop + evolved packages → private.

## 2. The three repos

| Repo | Visibility | License | Contents |
|---|---|---|---|
| `Kucatoo-Code` | public | MIT | generic harness (agents, mesh, memory, skills, tools, evals, workflow, web core) |
| `kucatoo-code-commercial` | **private** | proprietary | control plane = full harness + hosting/billing + Recuris |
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

    subgraph PUB["📦 Kucatoo-Code — PUBLIC (MIT)"]
        direction TB
        O1["model_harness/ — generic harness<br/>agents · mesh · core · memory · skills<br/>skilldag · tools · mcp · lsp · guards · validation<br/>evals · workflow · teams · domains · user_profiles · audio"]
        O2["web/ core app<br/>query · streaming · models · settings · skills · files<br/>vision · audio · video · stt · workflows · scheduler · eval"]
        O3["tests/ — OSS subset"]
        O4["docs/ — OSS docs · LICENSE"]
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

**Commercial web layer** (stubbed in public so imports still resolve):

```
model_harness/web/aliyun_dns.py        fly_client.py        clients.py
model_harness/web/hosting_tiers.py     subscriber_limits.py query_gates.py
model_harness/web/permissions.py       egress.py            guests.py
model_harness/web/routes_fly.py        routes_hosting.py    routes_billing.py
model_harness/web/pay_hub.py           clerk_admin.py       auth_clerk.py
```

**Recuris / memory evolution** (the moat):

```
model_harness/memory_evolution/   # the port (evolution loop, meta-agent, gate)
skill_memories/                   # evolved coding packages (proprietary data)
```

**Deployment / ops:**

```
fly.toml            docker-build.bat        docker-build.sh
scripts/stripe_cutover.py                   scripts/export_oss.py
```

**Commercial strategy / roadmap docs:**

```
docs/plan/          Plan-1.md               Plan-1k.md
Plan-Context-And-Server-Controls.md         Current-State-App.md
App-Review-v1.md    (review remaining root .md files per-file)
docs/wiki/history/                          # wiki diff churn — captured commercial env docs
docs/wiki/hosting.md                        # commercial
docs/wiki/control-plane-architecture.md     # commercial
```

**Runtime state + secrets (belt-and-braces, already gitignored):**

```
.env   certs/   backups/   data/   logs/   workspace/   uploads/
```

### 5.2 → PUBLIC (stays, MIT)

- `model_harness/{agents, mesh, core, memory, skills, skilldag, tools, mcp,
  lsp, guards, validation, evals, workflow, teams, domains, user_profiles,
  audio}` — minus the commercial web modules above.
- `model_harness/web/` core app: `app.py`, `routes*.py` (query, streaming,
  models/settings, skills, files, vision, audio, video, stt, workflows,
  scheduler, memory, eval, trace, feedback, history, workspaces, status),
  `query_stream.py`, `streaming.py`, `direct_chat.py`, `auth.py`,
  `auth_google.py`, `sessions.py`, `runtime.py`, `session_log.py`,
  `agent_runs.py`, `memory_proposals.py`, `voice_ws_server.py`.
- `templates/`, `static/` — minus billing/pricing copy.
- `tests/` — the OSS subset.
- `docs/` — OSS docs (`LICENSE`, README, CONTRIBUTING, SECURITY) minus `plan/`.
- `Dockerfile`, `requirements*.txt`, `pyproject.toml`, `pytest.ini`,
  `.env.example` (minus commercial key names).

### 5.3 The seam (mixed files → markers)

These files contain both OSS and commercial content; annotate them with
`# BEGIN-COMMERCIAL` / `# END-COMMERCIAL` (or the `<!-- -->` HTML variant) and
the exporter strips the blocks:

| File | What gets marked |
|---|---|
| `model_harness/web/app.py` | blueprint imports + registration for fly/hosting/billing/clerk/guests |
| `model_harness/web/__init__.py` | any commercial re-exports |
| `templates/settings.html` | plan/pricing card + billing controls |
| `templates/index.html` | footer `pay_hub_url` legal links (keep or gate) |
| `.env.example` | the Clerk block, the subscriber-cap block, the fly.io hosting block, and the Stripe billing block (all commented) — keep only the OSS provider keys (DEEPSEEK/GLM/KIMI/DASHSCOPE/MINIMAX) |

`model_harness/core/config.py` (provider registry) **stays public** — it is the
model catalog, not the commercial surface.

## 6. `scripts/export_oss.py` (the filter)

Stdlib-only. Manifest-driven, three rules + a secrets guard:

- **`PRIVATE_PATHS`** — omit entirely (deploy, docs, Recuris, secrets, state).
- **`COMMERCIAL_MODULES`** — replaced by a `__getattr__`-raising stub so any
  dangling OSS import fails loudly at attribute access, not at import time.
- **`STRIP_MARKERS`** — remove `# BEGIN/END-COMMERCIAL` and
  `<!-- BEGIN/END-COMMERCIAL -->` blocks.
- **Secrets guard** — fail on `.env`, `*.pem`, `*.key`, private-key banners,
  `ALIBABA_ACCESS_KEY_SECRET=`, `sk_live_`, `AKIA…`, etc.

Modes: `--dest <dir>` (export), `--list` (show the plan), `--check`
(fail on secrets). The destination is a fresh tree; force-push it to the
public repo.

## 7. Runbook (post go-live)

1. **Freeze the manifest** — finalize `PRIVATE_PATHS` / `COMMERCIAL_MODULES`
   and review the root `.md` files one by one (default private, open on review).
2. **Create the private repo** — fork/new from `master`, set **private** on
   GitHub, keep `Kucatoo-Pay` as-is.
3. **Annotate seams** — add `# BEGIN/END-COMMERCIAL` markers to `app.py`,
   `__init__.py`, `settings.html`, `.env.example`.
4. **Add Recuris** (per `recuris-integration` plan) under
   `model_harness/memory_evolution/`, behind a feature flag.
5. **Run the exporter** — `export_oss.py --check` then `--dest ../kucatoo-code-oss`.
6. **Push public** — force-push the export to `gillesmilaire/Kucatoo-Code`.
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
