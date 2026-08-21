# Hosting Roadmap — Reseller → Micro-VMs → Shared Host → Servers

**Date:** 2026-08-10 (revised 2026-08-14, re-checked 2026-08-15)
**Status:** stage 1–2 in progress. Revision 2026-08-14: tier set expanded
(Micro/Basic/Plus/Pro + volume options, live `yyz` USD pricing), owner tier
toggles added, payment centralizes on Kucatoo-Pay (embedded Stripe spine
shrinks to an entitlement client), Kucatoo-App-Deploy-Tool retired with its
`fly.py` REST client ported into Kucatoo-Code — see
`docs/plan/hosting-vm-tiers-and-lifecycle-2026-08-11.md` §§1, 6–8.
Re-check 2026-08-15 (after the query-path refactor): trial-cap enforcement
is DONE (corrected below); the gate now lives in `query_gates.py`; the
legacy in-Flask `/ws/voice` route was removed while the dedicated :5002
proxy keeps its connect-time auth; `routes_billing.py` / `routes_fly.py`
are untouched and still registered. Kucatoo-Pay and the deploy tool had
zero file changes in the same period.
**Related:** `docs/plan/argus-roadmap-status-2026-08-10.md` (core/agent work)

## Business/deployment model (decided)

Kucatoo-Code core stays **free, open source (MIT)**. Revenue comes from the
**hosted** edition: accounts, deployment, and convenience features (Clerk
auth today; Stripe billing and fly.io provisioning next).

**LLM keys policy (decided):** clients bring their **own provider keys**
(injected per deployment as fly secrets). Optionally, **shared keys with
usage caps for short trials** — the existing per-workspace cost/usage
tracking is the meter; a hard cap is the only new piece needed for trials.
Revisit key economics (reselling access, volume discounts) only once there
is volume to bargain with.

**Positioning (2026-08-16):** the provider harnesses (Kimi Code, Qwen
Code, DeepSeek Harness, z.ai) are single-provider silos. Kucatoo-Code's
moat is **neutrality**: one mesh across all of them, on the customer's
own VM, with their own keys — the provider harnesses become complements
(BYOK), not competitors. Shared DeepSeek quotas are starter fuel, not the
product.

## The four stages

### Stage 1 — Reseller (validate demand, manual ops)
Sell subscriptions via **Stripe**; provision each client **manually** (a
fly app per client is ~30 min of work — acceptable for the first 5–10).
Needs: Stripe products/prices + Checkout + webhook → a small **clients
table** mapping `clerk_user_id ↔ stripe_customer_id ↔ fly_app/subdomain ↔
status`. Even manual provisioning needs this record from day one.

### Stage 2 — Micro-VM per client (`<client>.kucatoo.ai`)
Every client gets their own fly.io machine + volume. **Isolation is by
construction** — own VM, own workspace/history — so no multi-tenancy code
in Kucatoo-Code itself. The **Sites tab (4th column) becomes the control
plane**: "deploy client" → tier + volume picker (Micro/Basic/Plus, see the
tiers plan §1 table) → fly Machines client (ported `fly.py`) → subdomain +
certs → secrets (client's provider keys) → health check. Finish the Sites
tab toward this.

Stage-2 bonus decided 2026-08-14: the small **Kucatoo-Sites registry
utility apps** (Apps-Pids, Kucatoo-Git, Tele-Prompter, …) become the first
Micro-tier tenants — they need a containerization sweep first (Dockerfile +
`start.sh` ENTRYPOINT per app; only KucatooV3 and Apps-Pids have a `stop.sh`
today and none has a `restart.sh`). See the registry mapping in the tiers
plan §1 notes.

### Stage 3 — Shared host, per-client sandboxes
Only when VM-per-client economics hurt. Introduces real multi-tenant code:
subdomain → tenant routing, per-tenant data partitioning, noisy-neighbor
controls. Deliberately deferred.

### Stage 4 — Full servers
Dedicated hardware (Hetzner/OVH-class) when clientele and experience make
it reasonable. Not designed for now.

## Integration pieces

| Piece | Role | State |
|---|---|---|
| Clerk | accounts + sign-in (env-gated) | **done** (full-stack, JWKS-verified) |
| Stripe | subscriptions, checkout, portal, webhooks | embedded spine **done** 2026-08-10 (`routes_billing.py` + webhook); decision 2026-08-14: **centralize on Kucatoo-Pay** (its checkout/portal/webhooks/entitlements are complete — 69 tests, test-mode acceptance run 2026-08-05); Kucatoo-Code shrinks to an entitlement client |
| fly.io | per-client micro-VMs | Dockerfile + fly.toml exist; flyctl CLI wrapper done 2026-08-10 (`routes_fly.py`); **tiered provisioning + REST client done 2026-08-15** (`fly_client.py` ported from the retired deploy tool; Machines API when `FLY_API_TOKEN` set, flyctl fallback for local dev) |
| Sites tab | operator control plane for client VMs | skeleton (staging/backup) + fly list/provision/destroy done; tier picker + toggles + upgrade/termination pending |
| Clients table | clerk ↔ stripe ↔ fly mapping + status | **done** (`clients.db`: subscription + tier/vm fields + `deployment_events` audit, 2026-08-10/11) |
| Usage caps | trial-tier ceiling on shared keys | **done** 2026-08-10 (`6574284`): trial ledger in `clients.db` (5 queries / 50k tokens / 48h → credit-denominated 2026-08-16: 5 queries / 30 credits / 48h, 1 credit = $0.01), model allowlist to `deepseek-v4-flash`, BYOK bypass via stored subscriber keys, 429 hard block with usage status, credit accounting in both direct-chat and agent paths; gate moved to `model_harness/web/query_gates.py` in the 2026-08-15 query refactor |
| Tier toggles | operator on/off per tier (new 2026-08-14) | spec only — `tier_config` table + owner Settings UI, see tiers plan §6 |

## Hardening checklist (applies at every stage)

- [x] Production WSGI server (waitress) — done 2026-08-11: `run_webapp.py`
      serves via waitress (8 threads) when `ENVIRONMENT=production`
      (set in fly.toml); werkzeug dev server remains for local dev.
- [x] Voice WS proxy (:5002) must not be exposed unauthenticated — done
      2026-08-11: connect-time auth on the proxy (`?token=` = API_TOKEN or
      a Clerk session JWT, closed with 4401 otherwise), enforced whenever
      any auth is configured; fully local dev stays open. (2026-08-15: the
      legacy in-Flask `/ws/voice` route was removed; the dedicated
      `model_harness/web/voice_ws_server.py` :5002 proxy carries this auth.)
- [ ] Hosted instances: `CLERK_REQUIRE_SIGNIN=true`, `API_TOKEN` +
      `MANAGER_TOKEN` set (via `fly secrets` — the :5001 supervisor does
      not read .env), `KUCATOO_REMOTE=1` (already in fly.toml).
- [x] Stripe webhook signature verification; webhook endpoint is
      unauthenticated-but-signed — done 2026-08-10 in the embedded spine;
      the requirement carries over to the Kucatoo-Pay hub (already
      verified there too).
- [ ] Secrets only via `fly secrets` / env — never in the image (already
      the convention; `.dockerignore` covers it).
- [ ] Per-client secrets on their VM = the client's own provider keys;
      trial tier = shared keys + usage cap.
- [ ] Certs: prefer wildcard `*.kucatoo.ai` (DNS challenge) over per-client
      hostname certs.
- [ ] Fleet updates: versioned image tags + a redeploy sweep from the
      Sites tab once N client VMs exist.

## Suggested build order

1. ~~Commit pending work~~ — done 2026-08-10 (`79624a6` Argus batch,
   `63ca5f1` Clerk/UI batch).
2. This roadmap doc (done).
3. ~~**Stripe spine**~~ — done 2026-08-10: `POST /api/billing/checkout`
   (subscription Checkout Session, metadata carries clerk_user_id +
   subdomain), `POST /api/billing/webhook` (signature-verified,
   auth-guard-exempt; handles checkout.session.completed /
   subscription.updated/deleted), `GET /api/billing/clients`, and the
   sqlite clients table at `<DATA_DIR>/clients.db`
   (`model_harness/web/clients.py`). Env: STRIPE_SECRET_KEY /
   STRIPE_WEBHOOK_SECRET / STRIPE_PRICE_ID (+ optional success/cancel URLs).
   *(Superseded by the 2026-08-14 central-hub decision: this spine stays
   until the Kucatoo-Pay wiring lands, then shrinks to an entitlement
   client — tiers plan §7.)*
4. ~~**Drive backup**~~ — done 2026-08-10: "Drive" button in the Files
   toolbar zips the selected entries and uploads to a "Kucatoo-Code
   Backups" folder in the operator's Google Drive
   (`GET /api/drive/status|connect|callback`, `POST /api/drive/backup`;
   drive.file scope, offline token at `<DATA_DIR>/drive_token.json`;
   reuses the GOOGLE_CLIENT_ID/SECRET OAuth client).
5. ~~fly provisioning client~~ + "provision client VM" in the Sites tab —
   done 2026-08-10 as the flyctl wrapper (`routes_fly.py`:
   `GET /api/fly/apps`, `POST /api/fly/provision`, provision-status,
   destroy); tiered provisioning continues per the tiers plan order below.
6. ~~Hardening pass (WSGI server, voice-WS exposure, tokens)~~ — done
   2026-08-11: waitress in production + voice-WS connect auth (see the
   hardening checklist); fly secrets still to be set per hosted deploy.
7. ~~Usage-cap enforcement for trial shared keys~~ — done 2026-08-10
   (`6574284`): trial ledger + limits in `clients.py`, enforcement in the
   query path (model allowlist to flash, BYOK bypass, 429 on exhausted
   quota, token accounting). The 2026-08-15 query refactor moved the gate
   into `model_harness/web/query_gates.py` — the tier model-availability
   annotation hook (below) slots in beside it.
8. ~~Slim Docker image (one Dockerfile + build arg) + push
   `kucatoo-code:slim` / `kucatoo-code:full`~~ — mechanism done 2026-08-15
   (`ARG BUILD`, `requirements-full.txt` split, build scripts, split tests
   green); image push pending registry credentials.
9. ~~Sites tab tier + volume picker and owner tier toggles~~ — done
   2026-08-15 (tiers plan §§2, 6): tier catalog + `tier_config` toggles,
   owner `/api/settings/tiers`, tier-aware `/api/fly/provision` with the
   subscription gate, deploy dialog + Settings toggle UI.
10. ~~Port the retired deploy tool's `fly.py` REST client into
    Kucatoo-Code~~ — done 2026-08-15 (`fly_client.py` + tier-lifecycle
    methods; `routes_fly.py` REST path when `FLY_API_TOKEN` set, flyctl
    fallback otherwise; offline client + route tests).
11. ~~Pay-hub wiring: entitlement polling for the deploy gate, provision-hook
    retarget, hub prod config~~ — Kucatoo-Code side done 2026-08-15
    (`pay_hub.py` poll + `/api/hosting/hook` grant/revoke receiver, both
    audited); hub-side prod config remains an operator checklist (Fly
    Postgres, live prices, per-product keys, live webhook, retarget
    `DEPLOY_HOOK_URL` at `/api/hosting/hook`).
12. ~~Upgrade/downgrade + termination safeguards~~ (tiers plan §§3–4) —
    both done 2026-08-15: tier change (billing-first proration + revert,
    machine memory/image updates, extend-only volumes, audit + health
    check) and termination (backup-verify → suspend + 7-day soft-delete →
    sweep destroy → DNS-cleanup note → status terminated, row kept;
    undo within the window; destroy now refuses client-row apps).

## Product tiers (locked 2026-08-16)

Positioning: Kucatoo-Code is the **neutral layer** over the provider
harnesses (Kimi Code / Qwen Code / DeepSeek Harness / z.ai are
single-provider silos; Kucatoo runs all of them through one mesh, on the
customer's own VM, with BYOK). We never compete on token-bucket size
against the providers' token plans — shared DeepSeek quotas are starter
fuel; heavy users bring their own provider plans (BYOK), which costs us
zero COGS.

**Founding prices** (Stripe price ids = founding prices; anchors are
marketing only; grandfathering is automatic because Stripe prices are
immutable — existing customers never see an increase):

| Tier | Founding/mo | Anchor | Quarterly (−15%) | Annual (−15%) | Shared models | Credits/mo | COGS cap/mo |
|---|---|---|---|---|---|---|---|
| Micro | **$12** | $16 | $10.20 | $10.20 | none (BYOK only) | 0 | $0 |
| Basic | **$19** | $24 | $16.15 | $16.15 | DeepSeek V4 Flash | 600 | **$6** |
| Plus | **$29** | $39 | $24.65 | $24.65 | Flash + V4 Pro | 1,000 | **$10** |
| Pro | **$49** | $69 | $41.65 | $41.65 | Flash + V4 Pro | 1,500 | **$15** |

Billing terms: monthly / quarterly / annual — quarterly and annual get a
15% discount (operator's choice; mirrors Kimi/z.ai's billing-term
discounts). Optional founder urgency ("first N founding members") —
publish one end condition and honor it; the anchor becomes the real
monthly price via new price ids after it expires.

**Customer-facing unit = credits** (1 credit = $0.01 of included model
usage). The ledger and gate run on dollars; credits are the stable
abstraction — a Flash and a Pro run debit different credit counts, and
the credit's meaning never changes when the provider reprices. No token
counts in customer copy.

**Unit economics (STAFF-ONLY — do not ship to customer docs; the served
wiki and help.html carry prices + credits only).** Worst case =
the customer maxes the shared-model cap every month. Token counts at the
DeepSeek peak card (flash $0.44/$1.32 per 1M in/out, pro $1.32/$3.96;
60/40 blend → flash ~$0.79/M, pro ~$2.38/M), pre-cache. Stripe ≈ 2.9% +
30¢. Infra = `yyz` tier defaults (Micro 1 GB / Basic 2 GB / Plus 3 GB /
Pro 5 GB volumes).

| Tier | Price | Credits (shared) | Infra | Fees | Model worst case | **Worst-case margin** | Typical margin (~30% cap) |
|---|---|---|---|---|---|---|---|
| Micro | $12 | 0 (BYOK) | $2.32 | $0.65 | $0 | **+$9.03 (75%)** | +$9.03 (75%) |
| Basic | $19 | 600 (~7.6M Flash) | $3.86 | $0.85 | $6.00 | **+$8.29 (44%)** | +$12.49 (66%) |
| Plus | $29 | 1,000 (~12.6M Flash / ~4.2M Pro) | $6.80 | $1.14 | $10.00 | **+$11.06 (38%)** | +$18.06 (62%) |
| Pro | $49 | 1,500 (~19M Flash / ~6.3M Pro) | $12.68 | $1.72 | $15.00 | **+$19.60 (40%)** | +$30.10 (61%) |

Real model cost sits below the sticker (cache hits 3.2% of input,
off-peak = half); caps charge at peak, so this table is the conservative
view.

**The grandfathered-price back-door:** caps are denominated in **operator
dollars**, never tokens. If provider rates rise, the customer's price and
credit balance stay fixed — the number of tokens a credit buys silently
declines, while the operator's exposure (the dollar cap) never moves. Rates are recalibrated
quarterly via the cost tracker; caps are env-tunable
(`SUBSCRIBER_CAP_*_USD`). Implemented 2026-08-16: `subscriber_limits.py`
+ `subscriber_usage` ledger + the query gate (model gating, over-cap
402 with BYOK/upgrade hint, own key always bypasses) + usage badge.
**No top-ups in v1** — BYOK and upgrades are the escape valves; bulk
token resale (Phase B below) comes later.

⚠️ **2026-08-17: DeepSeek's peak/off-peak repricing took effect** (off-peak
= half of peak; peak hours 01:00–04:00 and 06:00–10:00 UTC). The
headlines (+1,100%) were rises from the ultra-low intro prices — the
resulting card is still far BELOW our previous conservative estimates.
`core/config.py` recalibrated 2026-08-17 to the new PEAK rates (flash
$0.44/M in, $1.32/M out; pro $1.32/M in, $3.96/M out; cache hits 3.2%;
1M context both models). Caps charge at peak — off-peak and cache are
margin. The customer-facing credit balance is unchanged by the repricing;
internally, the token-equivalent behind each credit grew (Basic $6 now
≈ 7.6M Flash instead of ~1.67M at the old card). Revisit the caps only if
the next repricing moves rates above the card.

- **Flash shared-key trial allowance (decided 2026-08-10, credit-denominated
  2026-08-16): 5 queries OR 30 credits, whichever comes first, and the
  trial expires 48 hours after it starts.** 1 credit = $0.01 of included
  model usage (the same unit as subscriber plans; a run's credits = its
  cost). Enforcement maps to the existing usage tracking; new pieces: a
  per-client trial ledger (started_at, queries_used, credits_used) and a
  hard block in the query path when any of the three limits is hit, with
  a clear "trial exhausted — subscribe" response.
- Implementation hooks: the `clients` table already has the `tier` field
  (schema done 2026-08-11); remaining — the model list endpoint annotates
  models with availability for the caller's tier/keys; the UI disables (not
  hides) unavailable models with a "needs your own <provider> key" hint.
  Usage caps apply to the shared-key tier (trials especially).
- **Tier toggles (new 2026-08-14):** the operator can turn any tier on/off
  from Settings (owner) — disabled tiers disappear from new deploys,
  checkout and upgrades; running deployments are untouched. Spec: tiers
  plan §6.
- **Payment architecture (revised 2026-08-14):** Kucatoo-Pay is the
  central pay hub (single Stripe account, checkout/portal/webhooks/
  entitlements, provision hook). Kucatoo-Code polls its `/v1/entitlements`
  for the deploy gate and drops its own Stripe keys/webhook; the hub's
  provision hook targets Kucatoo-Code's provision endpoint after the
  deploy tool is retired. Identity bridge (Clerk ↔ hub email/metadata)
  is the one open decision — tiers plan §7.
- Revisit tiers/key economics only once there is volume to bargain with.

## Medium/long-term phases (deferred, recorded 2026-08-16)

- **Phase B — Power resale:** resell provider token-plan buckets (the
  $25/$99 wholesale plans) at markup for heavy users. The dollar ledger
  built for caps is the same ledger credit packs will use; the only real
  code is a one-time-payment checkout mode in the hub. Deliberately
  deferred.
- **Phase C — Self-host:** open-weight models for large clients +
  fine-tuning / post-training services (note: GLM-5.2 is MIT open
  weights — genuinely hostable). Stage-4 servers of this roadmap.
- **Phase D/E — Harness hosting + provider partnerships (ON HOLD):**
  hosting the other harnesses (ZCode / Kimi Code / Qwen Code / DeepSeek
  Harness). Gating is licensing/partnerships, not engineering — the hub
  is already multi-product. ZCode license check 2026-08-16: only
  Electron/Chromium runtime licenses ship, **no app-level license** —
  treat as proprietary until the vendor says otherwise. The operator is
  doing the licensing/partnership homework; nothing is scheduled.

## Open questions to revisit

- ~~Pricing vs fly micro-VM unit cost (~$2–5/mo per client VM) — sets the
  minimum subscription price in stage 2.~~ — answered 2026-08-14 with live
  `yyz` pricing: Micro $2.32–2.92, Basic $3.71–4.31, Plus $6.50–7.10, Pro
  $12.08–12.68 (USD, volume 1–5 GB); product-price suggestions above.
- **Hub ↔ Clerk identity bridge (OPEN, operator to decide):** Kucatoo-Pay
  has no Clerk; options are the email bridge + `metadata[clerk_user_id]`
  round-trip (recommended) or adding Clerk JWT validation to the hub.
  Never run two Stripe accounts — tiers plan §7.
- ~~Where the hub lives~~ — decided 2026-08-15: **fly.io + managed Fly
  Postgres** (basic tier, ~$38/mo USD). Managed DB wins for a one-man
  operation; the Alibaba Cloud box/Postgres option was considered and
  declined. Fixed operator overhead ≈ hub VM ($3.56) + Fly Postgres
  (~$38) ≈ **$42/mo** — covered by ~10 Micro/Basic subs or ~3 Plus subs at
  the suggested prices, before any margin. Pre-revenue lever implemented
  2026-08-15: the hub's **`STARTER_MODE`** runs the same production rules
  on a volume-backed SQLite file (~$4/mo total) with a one-command
  cutover to Postgres (`python -m app.starter_cutover`) when clients
  arrive.
- ~~Wildcard DNS limits~~ — resolved 2026-08-10: Alibaba Cloud DNS allows
  ~100k records per primary domain (all subdomains); free-edition caps are
  100k queries/day/domain and 5 subdomain levels — fine well past stage-2
  volume. coder.kucatoo.ai already set up successfully.
- **Trials on the operator's larger shared Alibaba Cloud instance** —
  candidate to undercut fly's per-client VM cost for the trial tier
  (target < $2/client sandbox). Trials don't need per-client VMs: the
  instance can host trial sandboxes (guest-sandbox precedent) until
  volume justifies paid fly VMs.
- When trial abuse appears: per-Clerk-user trial limits + email verification
  (Clerk supports both).
- **USD billing + FX (new 2026-08-14):** fly.io bills USD and product prices
  are USD, so Canadian customers see floating CAD totals — fine to start,
  but note it in checkout copy ("billed in USD") so there are no chargeback
  surprises.
