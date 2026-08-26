# Per-instance region selection — feature spec

Date: 2026-08-25 · Status: **implementing (A + B)** · Product: Kucatoo-Code hosting.

## 1. Goal

Let the **customer** (at checkout) and the **operator** (at provision) choose
which fly.io region an instance lives in, instead of the single hardcoded
`fra` (Frankfurt). Enables data-residency (GDPR → `fra`/`ams`/`cdg`) and
latency (instance near the customer's users).

Control plane stays in `iad` (Ashburn) — it is the manager, not the product.

## 2. Current state

- `routes_fly._region()` returns the single `FLY_APP_REGION` env (default `fra`),
  applied to **every** VM (create_app, create_volume, create_machine, release).
- Region is **not** stored per instance; change-tier would therefore re-use the
  global env, not the instance's real region.

## 3. Scope for this pass (A + B)

- **A — pick at create.** A region dropdown in the customer create dialog and the
  operator deploy picker; the choice rides checkout metadata (customer) or the
  provision body (operator) through to the grant/provision.
- **B — operator override.** The operator can set the region per instance at
  provision time (Sites tab).
- **C — region migration (deferred).** Moving an *existing* instance's volume to
  another region is a backup → destroy → recreate flow (fly volumes are
  region-pinned and can't move). Out of scope here; region is fixed at create
  for now.

## 4. Region catalog

`fly_client.FLY_REGIONS` — the 18 fly.io regions as `code → label`:
`ams arn bom cdg dfw ewr fra gru iad jnb lax lhr nrt ord sin sjc syd yyz`.

Exposed at `GET /api/fly/regions` (no operator guard — the list is public, so
both the customer and operator UIs can fetch it). Default region: `fra`.

## 5. Data model

`clients.region TEXT` (auto-migrated; existing rows backfill to `fra`).

## 6. Flow

```
customer: create dialog (tier + region) → /api/instances/create
  → pay_hub.checkout_url(region=…) → hub checkout metadata "region"
  → checkout.session.completed → notify_grant(region=…)
  → /api/hosting/hook (grant) → ensure_client(region=…) + provision(region)

operator: Sites deploy picker (tier + volume + region) → /api/fly/provision
  → provision(region) + persist region
```

Both converge on `run_provision`, which creates app/volume/machine/release in
the chosen region and persists `clients.region`.

## 7. Change-tier

`change_client_tier` reads the **stored** `clients.region` (falling back to the
env default) so an upgrade/downgrade stays in the instance's region — never the
global env.

## 8. Validation

`region` must be in `FLY_REGIONS`; otherwise 400. Blank → default `fra`.

## 9. Files

Control plane: `fly_client.py`, `clients.py`, `routes_fly.py`,
`routes_hosting.py`, `pay_hub.py`, `static/js/app.js`.
Hub: `schemas.py`, `stripe_client.py`, `routers/checkout.py`,
`routers/webhooks.py`, `provision_hook.py`.

## 10. Tests

Region persisted + used in provision; invalid region 400; change-tier keeps the
stored region; checkout carries region through the hub; dropdown wiring.
