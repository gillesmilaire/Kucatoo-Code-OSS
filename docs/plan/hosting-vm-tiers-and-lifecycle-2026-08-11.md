# Hosting: VM Tiers, Sites-tab Deploy Options, Lifecycle, and Provider Links

Date: 2026-08-11 (revised 2026-08-14, implemented 2026-08-15)
Status: all implementation steps done 2026-08-15 (steps 1–9): §1 docs +
§5 provider links + schema (phase 1, 2026-08-11); tier picker + toggles
(steps 4–5); fly.py REST port (step 6); pay-hub wiring (step 7);
upgrade/downgrade (step 8); termination safeguards (step 9). Remaining
operator-side only: hub prod config, image push to a registry, live
deployments. Revision 2026-08-14: tier table re-based on live fly.io
pricing (Toronto `yyz`, USD), Micro tier + 1/2/3/5 GB volume options
added, owner tier toggles specified (§6), and the payment / provisioning
architecture re-scoped around Kucatoo-Pay as the central hub (§7) with
the deploy tool's `fly.py` REST client ported into Kucatoo-Code (§8).
Related: `docs/plan/hosting-roadmap-2026-08-10.md`

This plan covers eight connected pieces:

1. Documenting micro-VM specs (help + wiki)
2. Sites tab: choosing deployment parameters (tier) per client
3. Upgrade / downgrade of a deployed client VM
4. Terminating a customer site, with safeguards
5. Settings page: provider plan / API-key links
6. Owner tier on/off toggles
7. Central pay hub (Kucatoo-Pay)
8. Provisioning client (deploy tool retired, fly.py ported)

---

## 1. VM tier specifications (documentation)

Done 2026-08-11: customer-facing version as `templates/help.html` section
19 ("Hosting tiers" + TOC entry + `.help-table` styles), operator-facing
version as `docs/wiki/hosting.md` (linked from `INDEX.md`; the
`architecture.md` clients.db row updated to match the new schema).

Measured facts (2026-08-11, this repo):

- Local `venv` = **1.4 GB** (Windows wheels; full build incl. torch/sentence-transformers lands ~2.5–3 GB in a Linux container).
- `data/` = **< 1 MB** (SQLite DBs + JSONL logs grow slowly; the client workspace is the real growth variable).
- No local model inference — CPU is mostly idle; **memory is the binding constraint**. Steady-state RSS ~250–400 MB.
- Heavy optional deps: `sentence-transformers`+torch (~2 GB), `chromadb`+`onnxruntime`. A "slim" requirements set (remote or keyword embeddings) installs in ~600–800 MB.

Pricing basis (2026-08-14, fly.io pricing page, Toronto `yyz`):

- All fly.io prices are **USD** — Canadian cards are converted by the bank,
  so CAD totals float with FX. Quote customers in USD.
- Machines: `shared-cpu-1x` = $2.17 (256 MB) / $3.56 (512 MB) / $6.35
  (1 GB) / $11.93 (2 GB) per month; extra RAM = $5.58/GB/mo.
- `shared-cpu-1x` tops out at **2 GB** — beyond that fly forces CPU you
  don't need (4 GB → 2x $23.87; 8 GB → 4x $47.73), so the economical
  tiers all sit on 1x.
- Volumes: $0.15/GB/mo (verify the volume line on the pricing page),
  sizes 1–500 GB, **extend-only** (no shrink).

Tier table to publish:

| Tier | fly.io size | RAM | Volume | Build | All-inclusive $/mo (yyz) | Fits |
|---|---|---|---|---|---|---|
| **Micro** | shared-cpu-1x | 256 MB | 1/2/3/5 GB (default 1) | slim (no torch) | 2.32–2.92 | cheapest BYOK chat; small utility apps from the Kucatoo-Sites registry |
| **Basic** | shared-cpu-1x | 512 MB | 1/2/3/5 GB (default 2) | slim (no torch) | 3.71–4.31 | BYOK chat, agents, TTS via provider APIs |
| **Plus** | shared-cpu-1x | 1 GB | 1/2/3/5 GB (default 3) | full (local embeddings) | 6.50–7.10 | semantic memory recall offline |
| **Pro** (later) | shared-cpu-1x | 2 GB | 1/2/3/5 GB (default 5) | full | 12.08–12.68 | heavy multi-agent / teams usage |
| Escape hatches (operator-assigned only) | shared-cpu-2x / -4x | 4 / 8 GB | 1–5 GB | full | 24.02+ / 47.88+ | not in the picker; manual assignment |

Notes:

- **Micro is genuinely tight**: measured RSS is 250–400 MB on the current
  build, so 256 MB works only with the slim image and light use. Position
  it as the cheapest BYOK tier *and* the utility tier for the small
  Kucatoo-Sites registry apps (Apps-Pids, Kucatoo-Git, Tele-Prompter,
  Kucatoo Pay, etc. — see the roadmap's registry mapping).
- The 2026-08-11 draft understated costs: Basic "~$2/mo" was the 256 MB
  machine price (the real Basic is $3.56 + volume) and Plus "~$5–6" is
  really $6.35 + volume. The table above is live `yyz` pricing.

Rules to state plainly:

- pip installs happen at **image build time only** — never on the VM (512 MB OOMs on builds). This matches fly.io's build-once/deploy-many model.
- 512 MB serves steady-state fine (RSS ~250–400 MB); it OOMs only if torch is loaded → torch must stay out of the Basic image. 256 MB (Micro) survives only on slim and light workloads — the operator can toggle Micro off when it turns out too tight (§6).
- Volumes can be extended upward without rebuild (`fly volumes extend`); RAM/CPU changes require a machine update (see §3).

**Where it goes:** both — a customer-facing short version in `templates/help.html` (Hosting tiers section) and the operator-facing detailed version in the wiki (`docs/wiki/architecture.md` or a new `docs/wiki/hosting.md`). The wiki version keeps the measured numbers and the slim/full build definition; help.html gets the tier table and "what tier do I need" guidance only.

---

## 2. Sites tab: deployment parameters per client

Current state: the Sites tab can provision a client VM on fly.io (one size) and lists/destroys apps.

Change deploy from one-size to **tier-selected**:

- Deploy dialog gets a **tier picker** (Micro / Basic / Plus; Pro hidden until defined) showing the table from §1 with live fly.io pricing (USD) and a **volume picker** (1/2/3/5 GB, defaults Micro 1 / Basic 2 / Plus 3 / Pro 5).
- Selection maps to concrete fly parameters: `vm.size` (shared-cpu-1x), `memory_mb` (256/512/1024/2048), volume size, and **which Docker image tag** to deploy (`kucatoo-code:slim` vs `kucatoo-code:full`) — the slim/full split is a build-time decision, so the tier picker is really picking (image, memory, volume).
- The picker is driven by the operator's **tier config** (§6): tiers toggled off render disabled ("not offered right now"); Pro stays hidden until defined. Escape-hatch sizes (4/8 GB) are never in the picker — operator-assigned.
- The chosen tier is persisted in `clients.db` (`clients` table: add `tier`, `vm_size`, `memory_mb`, `volume_gb` columns) so upgrade/downgrade (§3) and billing proration know the current state.
- Guard: deploy is blocked unless the client has an active subscription for the matching price. Decision 2026-08-14: **the guard asks the central pay hub** (Kucatoo-Pay, §7) for the client's entitlement instead of querying Stripe directly — one Stripe account, one price catalog. Plus (and Micro) deploy gating stays env-driven until their prices exist (`STRIPE_PRICE_ID_PLUS` / `STRIPE_PRICE_ID_MICRO`).

Open decision: two Docker images (slim/full) vs one image with a runtime flag. Two images is simpler to reason about and keeps torch out of Basic entirely — recommended. Resolved 2026-08-11: **two tagged images**; the build mechanism (one Dockerfile + build arg vs two Dockerfiles) is picked at implementation. (Unchanged 2026-08-14 — Micro and Basic share the slim tag; they differ only in memory/volume.)

---

## 3. Upgrade / downgrade

Two distinct mechanisms, both exposed in the Sites tab per client row:

- **RAM/CPU/volume change (same build):** `fly machines update --vm-memory` + `fly volumes extend`. Volume **shrink is not supported** by fly.io — downgrade of disk requires a new volume + data copy, so v1: volume is extend-only; downgrades adjust RAM/CPU only. Document this.
- **Build change (slim ↔ full):** redeploy the app with the other image tag. State lives on the volume, so a redeploy keeps data; brief downtime (~30–60 s) — warn in the UI.

Flow:

1. Operator picks new tier → confirmation dialog shows what changes (memory, disk, image, monthly delta) and the volume-shrink caveat. Tiers the operator has toggled off (§6) are not offered as targets; existing deployments on a disabled tier keep running.
2. Stripe subscription is updated first (proration on); only on success do we touch fly.io. If the fly call fails, the Stripe change is reverted and the error surfaced — never leave billing and infra disagreeing silently.
3. `clients.db` tier fields updated; the change is logged (who/when/old→new) to a `deployment_events` table so we have an audit trail.
4. Post-change health check: poll the app's `/api/health` (or equivalent) until 200 or timeout; report in the Sites tab.

---

## 4. Terminating a customer site — with safeguards

Termination destroys customer data. Safeguards, in order:

1. **Pre-checks:** only allowed when subscription is cancelled/expired (Stripe status not active/trialing) OR operator explicitly overrides with a reason. Active-subscription termination requires typing the subdomain + a written reason.
2. **Backup first, always:** before any destroy, trigger a Drive backup of the client VM's data dir to the client's Drive folder, and verify the upload completed. No verified backup → no destroy (override requires the written reason). Mechanism decided 2026-08-11: the Files-tab pipeline is sandboxed to the local workspace and cannot reach a client volume, so the backup is an **operator-side fly-ssh pull** — `flyctl ssh console -a <app> -C "tar czf - -C /data ."` streamed to a temp file, then uploaded via the existing Drive upload code. Nothing is added to the client app; the VM must be running (start it first if suspended).
3. **Two-step confirm:** dialog 1 states exactly what will be destroyed (app name, volume, subdomain) and that it is irreversible; dialog 2 requires typing the app name.
4. **Soft-delete window (recommended, cheap):** `fly apps suspend` (or scale to 0) for 7 days before `fly apps destroy`. A "pending deletion" state in `clients.db` with `deletion_scheduled_at`; a daily job destroys apps past the window. This gives an undo path for mistakes and billing disputes.
5. **Audit:** every termination (and near-termination) logged to `deployment_events` with operator identity, reason, backup URL, timestamps.
6. **Post-destroy cleanup:** remove subdomain DNS record (Alibaba DNS), mark `clients.status='terminated'`, keep the row (never delete the billing/audit record).

Immediate-destroy path stays available for accidental/test resources (the current "destroy" button), but only for apps with no client row attached.

---

## 5. Settings page: provider plan & API-key links

Done 2026-08-11: `_PROVIDER_LINKS` in `routes_settings.py` ships the link
pair per provider in the `/api/settings/keys` payload; the cards render
"Get a key ↗" / "Manage plan ↗" (new tab, `rel="noopener"`; one link when
plan lives on the same console). Also shipped: the owner-only "Operator
dashboards" block (Fly.io / Stripe / Clerk), gated on `ROLE_OWNER`.

Add a "Get a key / manage plan" link pair to each provider card in `templates/settings.html`. URLs from the operator's own bookmarks (2026-08-11):

| Provider | Models | API keys / console | Plan / billing |
|---|---|---|---|
| Kimi (Moonshot) | k3, k3-256k, kimi-for-coding, kimi-for-coding-highspeed | https://platform.kimi.com/console/api-keys | https://www.kimi.com/code/console |
| DeepSeek | deepseek-v4-pro, deepseek-v4-flash | https://platform.deepseek.com/usage | (same console) |
| GLM (Z.ai) | glm-5.2 | https://z.ai/manage-apikey/coding-plan/personal/usage | (same console) |
| Qwen (Alibaba ModelStudio / Bailian) | qwen3.7-max, qwen3.8-max | https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=plan#/efm/subscription/overview | https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=plan&commonbuy=1&orderType=buy#/efm/subscription/token-plan/personal |
| MiniMax | MiniMax-M3 | https://platform.minimax.io/console/personal-info | https://platform.minimax.io/subscribe/token-plan |
| OpenRouter | (routing TBD) | https://openrouter.ai/keys | https://openrouter.ai/credits |

Notes:

- The Qwen console URLs are region-pinned (`ap-southeast-1`) — matches the current international token-plan endpoint. When Chinese-mainland endpoints land, add a second link pair (mainland console) alongside, per the Settings page's existing "mainland coming soon" copy.
- OpenRouter URLs were not in the bookmarks; `/keys` and `/credits` are the canonical pages — verify before shipping.
- Links open in a new tab (`target="_blank" rel="noopener"`).
- These URLs are operator-console links (they require the user's own provider account) — that is exactly right for BYOK: the customer signs up with the provider, creates a key, pastes it into Settings.

Operator quick-links (for our own dashboards, candidates for a small "Operator" section visible only to owner role): Fly.io https://fly.io/dashboard, Stripe https://dashboard.stripe.com, Clerk https://dashboard.clerk.com.

---

## 6. Tier on/off toggles (owner)

The operator can turn each tier on or off without a code change or redeploy.

- New `tier_config` table in `clients.db` (`tier`, `enabled`, `price_id`,
  `memory_mb`, `volume_gb`, `image_tag`, `updated_at`), seeded from code
  defaults and migrated with the same PRAGMA pattern as the `clients`
  columns. Defaults: Micro/Basic/Plus enabled, Pro `enabled=0` until
  defined; escape hatches not rows (operator-assigned only).
- Owner-only `GET /api/settings/tiers` + `PATCH /api/settings/tiers`
  (toggle `enabled` per tier), rendered as a small toggle list in the
  Settings page's Operator block (next to the Operator dashboards links).
- Everything tier-shaped reads the config: the deploy picker (§2), the
  checkout price lookup, and the upgrade targets (§3).
- **Toggle-off is soft**: current deployments on a disabled tier keep
  running and billing; the toggle only removes the tier from new deploys,
  checkouts and upgrades. Env vars remain the hard gate for Stripe price
  ids (`STRIPE_PRICE_ID_*`).
- Record toggles in `deployment_events` (event_type `tier_toggle`,
  detail old→new) so the audit trail covers config changes too.

---

## 7. Central pay hub (Kucatoo-Pay)

Decision 2026-08-14: **Kucatoo-Pay is the central payment app** for the
Kucatoo family (review findings: complete FastAPI/SQLAlchemy hub — checkout,
signature-verified webhooks on 7 event types with idempotent event table,
Customer Portal, per-product entitlement API, migrations, Dockerfile +
fly.toml, 69 tests, documented test-mode acceptance run). Its real gaps are
configuration, not code: placeholder price ids, deploy-tool bridge pointing
at localhost, no live Stripe/Fly wiring.

Consequences for Kucatoo-Code:

- Kucatoo-Code's billing code **shrinks to a thin entitlement client**: the
  deploy/upgrade gate polls the hub's S2S `POST /v1/entitlements` (pull
  model — the hub is the single source of truth for billing, no push
  fan-out) using Kucatoo-Code's per-product API key. Its Stripe secret
  keys and webhook handling go away; `clients.db` keeps only what
  Kucatoo-Code owns: deployment state, `trial_usage` (shared-key trial
  ledger), `subscriber_keys` (BYOK keys for Settings) and the
  `deployment_events` audit. The hub's `customers`/`entitlements` tables
  are the billing record.
- The hub's provision hook (`DEPLOY_HOOK_URL` → `POST /api/clients` on
  grant, `/api/clients/{slug}/stop` on revoke) retargets from the retired
  deploy tool to Kucatoo-Code's provision endpoint — the hub stays
  pay-only, Kucatoo-Code stays deploy-only.
- Hub ops before go-live: Fly Postgres in production (the hub refuses
  SQLite when `ENVIRONMENT=production`), real price ids per product, live
  webhook endpoint, per-product key rotation.
- Hosting decision 2026-08-15: **the hub runs on fly.io with managed Fly
  Postgres** (basic tier, ~$38/mo USD) — managed DB = no backup/patching
  ops for a one-man operation. The Alibaba Cloud option (existing box +
  existing Postgres, $0 marginal cost) was considered and declined for
  that reason. This is the one real fixed cost in the hosting stack —
  amortized across client subscriptions (see the roadmap's operator-cost
  note).
- Cost lever implemented 2026-08-15: **`STARTER_MODE`** — pre-revenue,
  the hub can run the full production posture on a volume-backed SQLite
  file (~$4/mo total) instead of Postgres, with boot-time migrations,
  WAL, a loud boot warning, and a one-command exit
  (`python -m app.starter_cutover` copies customers/entitlements/
  webhook_events — the idempotency table — and bumps the SERIAL
  sequences). The expense is deferred, not eliminated: the mode owns its
  backups (volume snapshots) until the cutover.
- Identity bridge (OPEN, operator to decide): the hub has no Clerk while
  Kucatoo-Code identity IS Clerk. Recommended: keep the email-identity
  bridge plus the existing `metadata[clerk_user_id]` checkout contract;
  add Clerk JWT validation to the hub later if needed. Never run two
  Stripe accounts.

---

## 8. Provisioning client (deploy tool retired)

Decision 2026-08-14: the standalone **Kucatoo-App-Deploy-Tool** is retired.
It is a well-tested (67 offline tests) Flask prototype whose durable asset
is `deploytool/fly.py` — a pure-REST fly.io client (FLY_API_TOKEN,
api.machines.dev + GraphQL for IPs/certs) with no flyctl dependency. Its
weaknesses: no tiers (single env globals), no termination safeguards,
Cloudflare/OVH DNS instead of our Alibaba DNS, Google OAuth wired to dummy
secrets, no start.sh, and it never shipped.

- **Port `fly.py` into Kucatoo-Code**, replacing `routes_fly.py`'s
  Windows-bound flyctl subprocess wrapper (`~/.fly/bin/flyctl.exe`,
  DETACHED_PROCESS, in-memory deploy poller that dies on restart). The
  Sites tab remains the control plane, per roadmap stage 2.
- Porting checklist: keep apps/volumes/machines/IP/cert calls; add
  `machines update` (memory) + `volumes extend` (§3), `apps suspend` for
  the §4 soft-delete window, Alibaba DNS records, per-client secrets via
  `fly secrets`, and a `deployment_events` row per step.
- The daily destroy-overdue sweep becomes a proper background job (the
  deploy tool documented it as Windows Task Scheduler).

---

## Suggested implementation order

1. ~~Settings provider links (§5)~~ — done 2026-08-11: `_PROVIDER_LINKS`
   payload + card links + owner-only Operator dashboards block.
2. ~~Tier documentation in help.html + wiki (§1)~~ — done 2026-08-11:
   help.html section 19 + `docs/wiki/hosting.md`. (Tier table revised
   2026-08-14 — Micro tier, volume options, live `yyz` USD pricing.)
3. ~~`clients.db` schema additions (`tier`, vm fields, `deployment_events`)
   + migration~~ — done 2026-08-11: columns + `deployment_events` in
   `SCHEMA`, `_migrate()` PRAGMA-based ALTER for older DBs,
   `set_client_deployment()` / `record_deployment_event()` /
   `list_deployment_events()` helpers, covered by
   `tests/test_hosting_tiers.py`.
4. ~~Slim Docker image (one Dockerfile + build arg) + push
   `kucatoo-code:slim` / `kucatoo-code:full`~~ — mechanism done 2026-08-15:
   `Dockerfile` takes `ARG BUILD` (default `full` keeps the operator's own
   deploy unchanged); the heavy local-embedding stack moved to
   `requirements-full.txt` (sentence-transformers, chromadb, onnxruntime,
   hf chain); `docker-build.sh` / `docker-build.bat` build + tag both;
   `.dockerignore` trimmed (venv311/artifact dirs) — built **slim =
   883 MB** locally, full build validated in Docker; `tests/test_hosting_tiers.py`
   pins the split (12 tests green). Image **push pending** — registry
   credentials needed
   (`docker push kucatoo-code:slim && docker push kucatoo-code:full`).
5. ~~Sites tab tier picker + volume picker (§2) + tier toggles (§6)~~ —
   done 2026-08-15: `hosting_tiers.py` catalog (tier → image/memory/volume
   + price env); `tier_config` seeded in clients.db with owner
   GET/PATCH `/api/settings/tiers` (toggles audited to `deployment_events`);
   `/api/fly/provision` validates tier+volume, sizes the volume from the
   tier, deploys `--image <tag>`, gates on an active subscription when
   billing is configured (fail-open otherwise), persists the shape on the
   client row + audit, and best-effort applies `--vm-memory` after the
   deploy; deploy dialog (tier radios + volume select + slug + client) and
   tier badges in the Sites tab; Settings operator block gets the toggle
   list; operator-only gate on all fly endpoints; tests extended (41 green
   across hosting/routes-structure/billing).
6. ~~Port `deploytool/fly.py` into Kucatoo-Code, replacing the flyctl
   wrapper (§8); add `machines update` / `volumes extend` /
   `apps suspend` while in there.~~ — done 2026-08-15:
   `model_harness/web/fly_client.py` (ported REST client + GraphQL IPs/
   certs + `set_machine_memory` / `extend_volume` / `suspend_app` /
   `resume_app` / `list_apps`); `routes_fly.py` provisions synchronously
   through the Machines API when `FLY_API_TOKEN` is set (tier memory
   applied at machine creation, shared IPv4 + cert best-effort, destroy =
   machines → volumes → app) and keeps the flyctl path as the token-less
   local-dev fallback; `FLY_*` envs documented in `.env.example`;
   `tests/test_fly_client.py` (11 offline tests) + REST-path route tests
   (56 green across the fly/hosting/structure suites).
7. ~~Pay-hub wiring (§7): entitlement polling for the deploy gate, retarget
   the provision hook, hub prod config (Fly Postgres, live prices,
   per-product keys, live webhook).~~ — Kucatoo-Code side done 2026-08-15:
   `pay_hub.py` (POST `/v1/entitlements` poll with the per-product bearer
   key, 60 s cache, fail-open to the local clients.db check);
   `/api/hosting/hook` receiver (`routes_hosting.py`, guard-exempt,
   `HOSTING_HOOK_TOKEN` bearer): grant → provision through the same tier
   path with the price gate skipped (the hub is the gate), revoke →
   `suspend_app`; both audited (`operator="pay-hub"`); deploy gate prefers
   the hub when configured. Hub-side ops remain (operator actions):
   Fly Postgres attach, real price ids in `PRODUCT_PRICES`, per-product
   `ENTITLEMENT_API_KEYS`, live Stripe webhook, and point the hub's
   `DEPLOY_HOOK_URL` + token at Kucatoo-Code's `/api/hosting/hook`.
8. ~~Upgrade/downgrade (§3).~~ — done 2026-08-15:
   `POST /api/fly/change-tier` implements the ordered flow: validate
   (client row required, volume extend-only, no-op refused) → billing
   first (`update_subscription_price` with proration when the embedded
   spine is configured; hub-owned billing recorded with a note) → REST
   machine update (memory + image tag for slim↔full) + `extend_volume`
   when growing → clients.db + `tier_change` audit → best-effort health
   poll. On fly failure the Stripe change is reverted and
   `tier_change_failed` is audited. Sites tab: per-row "Tier" dialog
   (disabled/gated tiers, extend-only volume choices, health result).
   9 offline tests (73 green across the affected suites).
9. ~~Termination safeguards (§4)~~ — done 2026-08-15:
   `POST /api/fly/terminate` implements the ordered flow: pre-checks
   (active subscription → 409 requires override + written reason) →
   backup-first (operator-side fly-ssh tar pull of `/data` uploaded to
   Drive via the existing pipeline; no verified backup → refuse unless
   overridden with a reason) → soft-delete (suspend now,
   `deletion_scheduled_at` = now + `TERMINATION_GRACE_DAYS` default 7,
   audit `terminate_requested` / `pending_deletion`) →
   `POST /api/fly/terminate-undo` (restore + resume) →
   `POST /api/fly/sweep` (+ lazy sweep on `/api/fly/apps`) destroys due
   apps, records `dns_cleanup_pending` (Alibaba record removal is manual
   v1 — no Alibaba API client), marks `status='terminated'` (row kept),
   audits `terminated`. Immediate destroy now refuses apps with a client
   row (terminate is the only path). Sites tab: termination dialog with
   typed-name confirm, override re-prompt, pending-deletion badge.
   8 offline tests (79 green across the affected suites).

Each step keeps the test suite green: new routes → `EXPECTED_RULES` + `scripts/wiki_tables.py`; schema changes → offline tests against tmp DBs. The
Kucatoo-Sites registry's utility apps (Apps-Pids, Kucatoo-Git,
Tele-Prompter, …) are the first Micro-tier candidates once the slim image
and the containerization sweep (Dockerfile + start.sh ENTRYPOINT per app —
`stop.sh` exists only for KucatooV3/Apps-Pids today, `restart.sh` nowhere)
land in the roadmap's stage-2 batch.

2026-08-15 code fact (after the query-path refactor): the trial/subscription
gates live in `model_harness/web/query_gates.py`; `routes_billing.py`,
`routes_fly.py` and `routes_settings.py` are unchanged and still registered
in `routes.py` — the §2 deploy gate and the §6 toggle endpoints slot into
those existing modules, and the tier model-availability annotation belongs
beside the `query_gates.py` trial gate.
