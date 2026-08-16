# Hosting plan revision — working draft (2026-08-14)

Status: draft assembled while the Kucatoo-Pay / Kucatoo-App-Deploy-Tool
reviews run. To be merged into:
- `docs/plan/hosting-vm-tiers-and-lifecycle-2026-08-11.md`
- `docs/plan/hosting-roadmap-2026-08-10.md`
- `docs/wiki/hosting.md`
- `templates/help.html` §19

---

## 1. Verified fly.io pricing — Toronto (`yyz`), USD

Source: fly.io pricing page (operator pasted the Machines table, 2026-08-14).
fly.io bills in **USD** (all "$" figures on the page are US dollars; a
Canadian card is converted by the bank, so the CAD cost floats with FX).

Machine rows relevant to Kucatoo (shared CPU; app is RAM-bound, CPU idle):

| Preset | RAM | $/mo (yyz) |
|---|---|---|
| shared-cpu-1x | 256 MB | 2.17 |
| shared-cpu-1x | 512 MB | 3.56 |
| shared-cpu-1x | 1 GB | 6.35 |
| shared-cpu-1x | 2 GB | 11.93 |
| shared-cpu-2x | 2 GB | 12.71 |
| shared-cpu-2x | 4 GB | 23.87 |
| shared-cpu-4x | 8 GB | 47.73 |

Extra RAM above a preset's base = $5.58/GB/mo. Volumes: $0.15/GB/mo
(CONFIRM on the page — not in the pasted section), sizes 1–500 GB,
extend-only. First shared IPv4 included; egress for North America: CONFIRM.

## 2. New tier table (replaces the 2026-08-11 one)

| Tier | CPU | RAM | Image | Volumes | All-inclusive $/mo (yyz) |
|---|---|---|---|---|---|
| Micro | 1x | 256 MB | slim | 1/2/3/5 GB (default 1) | 2.32 / 2.47 / 2.62 / 2.92 |
| Basic | 1x | 512 MB | slim | 1/2/3/5 GB (default 2) | 3.71 / 3.86 / 4.01 / 4.31 |
| Plus | 1x | 1 GB | full | 1/2/3/5 GB (default 3) | 6.50 / 6.65 / 6.80 / 7.10 |
| Pro (later) | 1x | 2 GB | full | 1/2/3/5 GB (default 5) | 12.08 / 12.23 / 12.38 / 12.68 |
| Escape hatch 4 GB | 2x | 4 GB | full | 1–5 GB | 24.02 – 24.62 |
| Escape hatch 8 GB | 4x | 8 GB | full | 1–5 GB | 47.88 – 48.48 |

Key facts to keep in the docs:
- shared-cpu-1x tops out at 2 GB RAM — beyond that fly forces CPU you don't
  need (4 GB → 2x, 8 GB → 4x), so the economical tiers all sit on 1x.
- The old table understated: Basic "~$2/mo" was the 256 MB machine; real
  Basic is $3.56 + volume. Plus is $6.35 + volume, not $5–6.
- Micro (256 MB) only works with the slim image — measured RSS is
  250–400 MB on the current build, so Micro is genuinely tight. Position it
  as (a) cheapest BYOK-chat tier and (b) the utility tier for the small
  Kucatoo-Sites registry apps (see §5).
- Suspended VM = volume-only billing ($0.15–0.75/mo) → cheap soft-delete.

## 3. Tier toggle (new feature — owner-controlled)

- Owner-only block in Settings (next to the Operator dashboards block),
  persisted in `clients.db` as a new `tier_config` table
  (tier, enabled, price_id, memory_mb, volume_gb, image_tag, updated_at),
  seeded from code defaults on first connect (same PRAGMA-migration
  pattern as `clients`).
- GET `/api/settings/tiers` (owner) returns the config; PATCH
  `/api/settings/tiers` toggles `enabled` per tier. Payload drives:
  - the Sites-tab deploy picker (disabled tiers greyed out, hidden Pro
    stays hidden),
  - `POST /api/billing/checkout` (price lookup per tier),
  - upgrade/downgrade targets (§3 of the plan).
- Toggle-off is soft: existing deployments on a disabled tier keep running
  and billing; the toggle only stops NEW deploys/upgrades to that tier.
  Env gates stay as the hard layer (STRIPE_PRICE_ID_PLUS etc.).
- Env-vs-DB decision: DB table is the runtime truth for the operator UI;
  env vars remain the bootstrap/secret layer (Stripe price ids).

## 4. Linux script inventory (registry scan, 2026-08-14)

start.sh exists (Linux-ready bash): KucatooV3, Apps-Pids, SkillDAG,
Tele-Prompter, Kucatoo-Code (dev/beta/prod), BaseLayer-Studio,
Voice-Master, AI-Tutor, Kucatoo-Producer, Kucatoo-Git (dev/beta/prod),
Kucatoo-Sites, Kucatoo-Pay. Kucatoo-Sites' start.sh is genuinely
cross-platform (venv Scripts vs bin, browser-open per OS).

stop.sh: only KucatooV3 and Apps-Pids. restart.sh: none anywhere.

Windows-only today (.bat, no .sh): Kucatoo-File-Manager,
Kucatoo-Authoring-Assistant, Kucatoo-Video (T2V I2V). Deploy tool: no
scripts (review in flight).

Container implication: a start.sh alone isn't enough for fly.io — each app
needs a Dockerfile (only Kucatoo-Code, SkillDAG, Kucatoo-Pay,
Kucatoo-App-Deploy-Tool, Voice-Master, KucatooV3 have one). Add to the
roadmap: "utility-app containerization sweep" — Dockerfile + start.sh
ENTRYPOINT + stop.sh (trap SIGTERM) per registry app before Micro/Basic
deploys.

## 5. Micro-tier registry candidates (from projects.json, 21 projects)

Strong Micro candidates (lightweight, no local inference): Apps-Pids,
Kucatoo-Git, Kucatoo-Sites (control plane — special case, it shells out to
flyctl), Tele-Prompter, Kucatoo Pay, Kucatoo-App-Deploy (pending review).
Micro→Basic: Kucatoo-File-Manager. Basic: AI-Tutor. Basic→Plus:
Kucatoo-Code/SkillDAG, Authoring-Assistant, Producer. Plus+:
BaseLayer Studio, Voice Master, T2V I2V, KucatooV3. Not VMs: third-party
harness tools.

## 6. Licensing note

Kucatoo-Code root already has a LICENSE (MIT) and README says "Licensed
under MIT" — matches the roadmap's "core free, open source (MIT), revenue
from the hosted edition" and the user's future open-source plan. No change
needed; keep the hosted-only parts (billing keys, operator URLs, flyctl
wiring) out of what an open-source distribution would need.

## 7. Pay architecture — Kucatoo-Pay review (2026-08-14)

kucatoo-pay is NOT an empty shell — it is a working FastAPI/SQLAlchemy
billing hub:
- checkout, signature-verified webhooks (7 event types, idempotent on
  event-id PK), Customer Portal, per-product entitlement API, migration
  runner, Dockerfile + fly.toml, 69 tests, 2026-08-05 test-mode acceptance
  run documented.
- Ports: hub :8081 local / :8080 in Docker; Deploy-Tool (separate Flask
  app) :8080, bridged via DEPLOY_HOOK_URL (POST /api/clients on grant,
  /api/clients/{slug}/stop on revoke).
- Auth: per-product bearer API keys + return_url allow-list; identity
  bridge = paying-email → ALLOWED_EMAILS. No Clerk today.
- Registry: does not read projects.json; its own DB; email → slug mapping.
- Real gaps = config/ops only: placeholder price_xxx ids, deploy-tool
  pointing at localhost, no live Stripe/Fly wiring.

Recommendation (a): adopt kucatoo-pay as the central pay hub, then
SHRINK Kucatoo-Code's embedded billing spine (routes_billing.py + the
Stripe parts of clients.db) to a thin entitlement-polling client
(tier/status lookup per clerk_user_id). One webhook fan-out (hub →
Kucatoo-Code), one Stripe account, one price catalog. Keep clients.db for
deployment state + audit (deployment_events) — that part is not a
duplicate.

Outstanding design decision for the operator:
- Kucatoo-Pay has no Clerk. Kucatoo-Code's identity IS Clerk
  (clerk_user_id ↔ stripe_customer_id already in clients.db). Options:
  (1) add Clerk JWT auth to the hub so both share one identity;
  (2) keep the email bridge (paying-email ∈ ALLOWED_EMAILS) and pass
  clerk_user_id as checkout metadata both ways (Kucatoo-Code already
  sends metadata[clerk_user_id] today — reuse that contract);
  (3) two Stripe accounts (hub own + Kucatoo-Code own) — NOT recommended.

## 8. Deploy tool architecture — Kucatoo-App-Deploy-Tool review (2026-08-14)

Well-tested (67 offline tests) Flask prototype, but superseded:
- fly.py = pure-REST fly.io client (FLY_API_TOKEN, api.machines.dev + GraphQL
  for IP/certs): apps/volumes/machines/IP/cert lifecycle, rollback on
  failure, 30-day destroy-overdue sweep. No flyctl, fully cross-platform —
  THE durable asset.
- DNS: Cloudflare/OVH/none — no Alibaba (Kucatoo-Code uses Alibaba).
- Own SQLite (clients + event log), Google OAuth login (broken: dummy
  GOOGLE_CLIENT_ID/SECRET in .env), SERVICE_TOKEN API for the pay hub.
- No tiers (single env globals), no termination safeguards, no start.sh,
  Windows-only cron assumption, abandoned since early setup (oldest files =
  .env/deploytool.db).

Recommendation (b): retire the standalone tool; PORT deploytool/fly.py into
Kucatoo-Code, replacing routes_fly.py's Windows-bound flyctl subprocess
wrapper. Sites tab stays the control plane (matches roadmap stage 2).
Porting additions: machines update / volumes extend (§3), apps suspend
(§4 soft-delete), Alibaba DNS, per-client fly secrets, deployment_events
audit. Retarget the pay hub's DEPLOY_HOOK_URL (POST /api/clients) at
Kucatoo-Code's provision endpoint. Rationale: tiers need Stripe gating +
clients.db + Drive backup + Clerk identity, all of which live in
Kucatoo-Code; duplicating them in a standalone tool is worse than one
well-scoped port.

## 9. Recorded decisions (2026-08-14, all veto-able by the operator)

1. Adopt Kucatoo-Pay as the central pay hub; shrink Kucatoo-Code's Stripe
   spine to an entitlement client.
2. Retire Kucatoo-App-Deploy-Tool; port its fly.py REST client into
   Kucatoo-Code's Sites tab.
3. Tiers: Micro/Basic/Plus/Pro (1x) + 4/8 GB operator-assigned escape
   hatches; volume choices 1/2/3/5 GB per tier; USD pricing; toggles
   owner-controlled in Settings.
4. Identity bridge (OPEN, operator to choose): hub has no Clerk. Options:
   (1) metadata[clerk_user_id] round-trip (recommended, already sent at
   checkout), (2) add Clerk JWT validation to the hub, (3) email bridge
   via ALLOWED_EMAILS. Never two Stripe accounts.
5. Product price suggestion (operator decides): infra cost Basic $3.71–4.31
   vs current $8/mo product price → margin ok (~2×); Plus infra $6.50–7.10
   needs product ≥ $14 to keep the same ratio; Pro infra $12.08–12.68 →
   product ≥ $24; Micro infra $2.32–2.92 → product ~$5. Remember Stripe
   fees (~3%) and USD/CAD FX on top.

