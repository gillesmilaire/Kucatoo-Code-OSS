# Hosting Roadmap — Reseller → Micro-VMs → Shared Host → Servers

**Date:** 2026-08-10
**Status:** discussion outcome, pre-implementation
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
plane**: "deploy client" → fly Machines API → subdomain + certs → secrets
(client's provider keys) → health check. Finish the Sites tab toward this.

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
| Stripe | subscriptions, checkout, portal, webhooks | not started |
| fly.io | per-client micro-VMs (Machines API) | Dockerfile + fly.toml exist; no API client yet |
| Sites tab | operator control plane for client VMs | skeleton (staging/backup today) |
| Clients table | clerk ↔ stripe ↔ fly mapping + status | not started |
| Usage caps | trial-tier ceiling on shared keys | metering exists, cap is new |

## Hardening checklist (applies at every stage)

- [x] Production WSGI server (waitress) — done 2026-08-11: `run_webapp.py`
      serves via waitress (8 threads) when `ENVIRONMENT=production`
      (set in fly.toml); werkzeug dev server remains for local dev.
- [x] Voice WS proxy (:5002) must not be exposed unauthenticated — done
      2026-08-11: connect-time auth on the proxy (`?token=` = API_TOKEN or
      a Clerk session JWT, closed with 4401 otherwise), enforced whenever
      any auth is configured; fully local dev stays open.
- [ ] Hosted instances: `CLERK_REQUIRE_SIGNIN=true`, `API_TOKEN` +
      `MANAGER_TOKEN` set (via `fly secrets` — the :5001 supervisor does
      not read .env), `KUCATOO_REMOTE=1` (already in fly.toml).
- [ ] Stripe webhook signature verification; webhook endpoint is
      unauthenticated-but-signed.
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
4. ~~**Drive backup**~~ — done 2026-08-10: "Drive" button in the Files
   toolbar zips the selected entries and uploads to a "Kucatoo-Code
   Backups" folder in the operator's Google Drive
   (`GET /api/drive/status|connect|callback`, `POST /api/drive/backup`;
   drive.file scope, offline token at `<DATA_DIR>/drive_token.json`;
   reuses the GOOGLE_CLIENT_ID/SECRET OAuth client).
5. **fly provisioning client** + "provision client VM" in the Sites tab
   (stage-2 enabler).
6. ~~Hardening pass (WSGI server, voice-WS exposure, tokens)~~ — done
   2026-08-11: waitress in production + voice-WS connect auth (see the
   hardening checklist); fly secrets still to be set per hosted deploy.
7. Usage-cap enforcement for trial shared keys.

## Product tiers (first decision, 2026-08-10)

- **Kucatoo-Coder Basic BYOK — $8 USD/month recurring** (test-mode price id
  `price_1U2vnzLHj4B38tEsPP2oHvnH`). Basic includes **DeepSeek V4 Flash on
  shared operator keys** — a Basic client needs no keys at all. All other
  providers require the client's own keys (BYOK): their models should render
  grayed/disabled in the model picker for key-less clients.
- **Flash shared-key trial allowance (decided 2026-08-10): 5 queries OR
  50,000 tokens, whichever comes first, and the trial expires 48 hours
  after it starts.** Enforcement maps to the existing usage tracking
  (queries + tokens per workspace are already metered in
  workspace_stats); new pieces: a per-client trial ledger (started_at,
  queries_used, tokens_used) and a hard block in the query path when any
  of the three limits is hit, with a clear "trial exhausted — subscribe"
  response.
- Implementation hooks when this lands: clients table gains a `tier` field;
  the model list endpoint annotates models with availability for the
  caller's tier/keys; the UI disables (not hides) unavailable models with a
  "needs your own <provider> key" hint. Usage caps apply to the shared-key
  tier (trials especially).
- Revisit tiers/key economics only once there is volume to bargain with.

## Open questions to revisit

- Pricing vs fly micro-VM unit cost (~$2–5/mo per client VM) — sets the
  minimum subscription price in stage 2.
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
