---
title: Hosting — VM tiers, lifecycle, provider links
sources: [Dockerfile, requirements.txt, fly.toml, model_harness/web/routes_fly.py, model_harness/web/clients.py, model_harness/web/routes_settings.py, model_harness/web/routes_billing.py]
verified_at: 2026-08-11
---

# Hosting — VM tiers and client-VM lifecycle

Operator-facing reference for the hosted edition: one fly.io micro-VM per
client (stage 2 of the hosting roadmap), how the tiers map to concrete fly
parameters, and the lifecycle rules for deploy, up/downgrade and
termination. The customer-facing short version lives in `templates/help.html`
(section 19, "Hosting tiers"). Design context:
`docs/plan/hosting-vm-tiers-and-lifecycle-2026-08-11.md`.

## Measured sizing facts (2026-08-11)

- Local `venv` = **1.4 GB** (Windows wheels); a full Linux container build
  incl. torch/sentence-transformers lands ~2.5–3 GB.
- `data/` = **< 1 MB** (SQLite DBs + JSONL logs grow slowly; the client
  workspace is the real growth variable).
- No local model inference — CPU is mostly idle; **memory is the binding
  constraint**. Steady-state RSS is ~250–400 MB.
- Heavy optional deps: `sentence-transformers` + torch (~2 GB),
  `chromadb` + `onnxruntime`. A "slim" requirements set (remote or keyword
  embeddings) installs in ~600–800 MB.

## Tier table

| Tier | fly.io size | RAM | Volume | Build | Indicative cost | Fits |
|---|---|---|---|---|---|---|
| **Basic** | shared-cpu-1x | 512 MB | 3 GB | slim (no torch) | ~$2/mo | BYOK chat, agents, TTS via provider APIs |
| **Plus** | shared-cpu-1x | 1 GB | 8 GB | full (local embeddings) | ~$5–6/mo | semantic memory recall offline |
| **Pro** (later) | shared-cpu-2x | 2 GB | 10 GB | full | ~$10–12/mo | heavy multi-agent / teams usage |

A tier is really a triple: **(Docker image, memory, volume)**. The
slim/full split is a build-time decision — `pip install` happens only at
image build time, never on the VM (a 512 MB machine OOMs on builds; this
matches fly.io's build-once/deploy-many model). 512 MB serves steady state
fine; it OOMs only if torch is loaded, so torch must stay out of the slim
image. `sentence-transformers` is already isolated under the "Optional
extras" block in `requirements.txt` and degrades to remote/keyword
embeddings when absent — that is the slim/full seam.

Rules:

- Volumes can be extended upward without rebuild (`fly volumes extend`);
  **fly.io cannot shrink a volume** — downgrades adjust RAM/CPU only.
- RAM/CPU changes are a machine update (`fly machines update --vm-memory`).
- Deploy is blocked unless the client has an active Stripe subscription
  for the matching price (`clients.has_active_subscription()`;
  Basic price exists — `price_1U2vnzLHj4B38tEsPP2oHvnH` — Plus price is
  gated on `STRIPE_PRICE_ID_PLUS` being set).

## Current provisioning path (`routes_fly.py`)

No fly API client — `routes_fly.py` wraps the local `flyctl` CLI
(`~/.fly/bin/flyctl.exe`) via subprocess; the CLI carries the operator
login. Routes: `GET /api/fly/apps`, `POST /api/fly/provision`
(apps create → volumes create → background `flyctl deploy` from the repo
root), `GET /api/fly/provision-status/<name>`, `POST /api/fly/destroy`
(prefix guard + app-name confirmation). As of 2026-08-11 the volume size
is hardcoded 10 GB, region `fra`, and every client deploys the shared
`fly.toml`/`Dockerfile` — the tier picker (image/memory/volume per
client) is the next step and will parameterize this path.

## State: `clients.db`

`clients` rows carry the deployment shape alongside the subscription:
`tier`, `vm_size`, `memory_mb`, `volume_gb` (added by `_migrate()` for
databases created before the hosting-tiers schema — SQLite has no
`ADD COLUMN IF NOT EXISTS`, so the migration checks
`PRAGMA table_info(clients)` on connect and applies missing columns).
`set_client_deployment()` updates these fields.

`deployment_events` is the append-only audit trail: every deploy, tier
change and termination (including near-terminations) is recorded with
operator identity, reason, a free-form `detail` (JSON old→new values,
backup URL, or error) and a timestamp. Rows are never deleted — the
clients row and its events remain the billing/audit record after a site
is terminated (`status='terminated'`, row kept).

## Upgrade / downgrade (design)

- **RAM/CPU/volume change, same build:** `fly machines update --vm-memory`
  + `fly volumes extend`. Disk is extend-only (see above).
- **Build change (slim ↔ full):** redeploy with the other image tag.
  State lives on the volume so data survives; expect ~30–60 s downtime —
  warn in the UI.
- Order of operations: Stripe subscription updated first (proration on);
  only on success touch fly.io. If the fly call fails, revert the Stripe
  change and surface the error — billing and infra must never disagree
  silently. Then update `clients` tier fields and log to
  `deployment_events`; finish with a health-check poll of the app until
  200 or timeout.

## Termination safeguards (design)

Termination destroys customer data; the safeguards, in order:

1. **Pre-checks** — only when the subscription is cancelled/expired, or an
   explicit operator override with a written reason (active-subscription
   termination also requires typing the subdomain).
2. **Backup first, always** — pull the client volume's `/data` to the
   operator's machine via fly-ssh (`flyctl ssh console -a <app> -C
   "tar czf - -C /data ."`, decision 2026-08-11: operator-side pull, no
   export endpoint in the client app; the VM must be running), then upload
   the archive to the client's Drive folder via the existing Drive
   pipeline. No verified backup → no destroy.
3. **Two-step confirm** — dialog 1 states exactly what is destroyed and
   that it is irreversible; dialog 2 requires typing the app name.
4. **Soft-delete window** — suspend for 7 days before destroy
   (`deletion_scheduled_at` + daily sweep), giving an undo path for
   mistakes and billing disputes.
5. **Audit** — every termination/near-termination to `deployment_events`.
6. **Post-destroy cleanup** — remove the subdomain's DNS record (Alibaba
   DNS), mark `clients.status='terminated'`, keep the row.

Immediate destroy stays available for accidental/test resources with no
client row attached (the current destroy button).

## Settings provider links

`routes_settings.py` ships per-provider console links (`_PROVIDER_LINKS`)
rendered on the Settings cards: "Get a key" and (where separate) "Manage
plan" — the providers' own consoles, correct for BYOK (customer signs up
with the provider, pastes the key into Settings). Qwen URLs are
region-pinned to `ap-southeast-1` (international token-plan console);
when mainland endpoints land, add a mainland link pair alongside. The
Settings page also shows an owner-only "Operator dashboards" block
(Fly.io / Stripe / Clerk), gated on `g.user_role == ROLE_OWNER`.
