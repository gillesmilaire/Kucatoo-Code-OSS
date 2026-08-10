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

- [ ] Production WSGI server (waitress/gunicorn) — Dockerfile runs the
      werkzeug dev server today.
- [ ] Voice WS proxy (:5002) must not be exposed unauthenticated — fold
      behind the single service port or require the session credential.
- [ ] Hosted instances: `CLERK_REQUIRE_SIGNIN=true`, `API_TOKEN` +
      `MANAGER_TOKEN` set, `KUCATOO_REMOTE=1` (already in fly.toml).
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
3. **Stripe spine**: products + Checkout + webhook + clients table
   (stage-1 enabler).
4. **fly provisioning client** + "provision client VM" in the Sites tab
   (stage-2 enabler).
5. Hardening pass (WSGI server, voice-WS exposure, tokens) before the
   first real client VM.
6. Usage-cap enforcement for trial shared keys.

## Open questions to revisit

- Pricing vs fly micro-VM unit cost (~$2–5/mo per client VM) — sets the
  minimum subscription price in stage 2.
- Wildcard DNS for kucatoo.ai: confirm the domain's DNS provider supports
  the challenge needed for a wildcard cert.
- When trial abuse appears: per-Clerk-user trial limits + email verification
  (Clerk supports both).
