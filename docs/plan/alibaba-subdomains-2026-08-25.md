# `*.kucatoo.ai` public subdomains via Alibaba DNS — feature spec

Date: 2026-08-25 · Status: **implemented (inactive until the RAM key is set)** ·
Product: Kucatoo-Code hosting.

## 1. Goal

Give every customer VM a public `<slug>.kucatoo.ai` hostname in addition to its
`.fly.dev` one. The `.fly.dev` URL always works; the `.kucatoo.ai` one is the
nicer, branded URL. fly.io issues a per-subdomain TLS cert once the DNS resolves.

## 2. Why per-record, not a wildcard

Each VM is its own fly.io app, so a single `*.kucatoo.ai` CNAME can't point at
them all. We create **one CNAME per VM**: `<slug>.kucatoo.ai → <app>.fly.dev`.

## 3. What was built

- **`model_harness/web/aliyun_dns.py`** — a small Alibaba Cloud DNS (alidns)
  client: `AddDomainRecord` / `DeleteDomainRecord`, signed with the RPC
  signature v1.0 (HMAC-SHA1). Verified byte-for-byte against
  `aliyun-python-sdk-core`'s `rpc_signature_composer` (golden test).
- **`clients.db`** — new `dns_record_id TEXT` column (auto-migrated).
- **Provision** (`_provision_rest`) — after the app is created, create the CNAME
  and store its `RecordId` on the client row; then request the fly cert (best
  effort, as before).
- **Sweep** (`_sweep_terminations`) — after the VM is destroyed, delete the
  CNAME record (best-effort) and audit it as `dns_cleanup` (replaces the old
  manual `dns_cleanup_pending` note).

**Fail-open throughout:** no keys / failed call = no DNS record, but provision
and destroy proceed unchanged.

## 4. Env / secrets (the part the operator does)

Set these on the **control plane** (`kucatoo-code`) — no other app needs them:

```
ALIBABA_ACCESS_KEY_ID=<RAM AccessKey id>
ALIBABA_ACCESS_KEY_SECRET=<RAM AccessKey secret>
FLY_APP_DOMAIN=kucatoo.ai          # already set
```

The RAM key must be scoped to DNS only — attach the built-in policy
**`AliyunDNSFullAccess`** (no wider scope). It's $0; no new fly resources.

> These are secrets. Use `flyctl secrets set -a kucatoo-code ALIBABA_ACCESS_KEY_ID=… ALIBABA_ACCESS_KEY_SECRET=…`.

## 5. Activation checklist (operator)

1. Create a RAM user + AccessKey in the Alibaba console; attach
   `AliyunDNSFullAccess`.
2. `flyctl secrets set -a kucatoo-code ALIBABA_ACCESS_KEY_ID=… ALIBABA_ACCESS_KEY_SECRET=…`.
3. Deploy the control plane (picks up the code — it is already committed).
4. Provision a new instance; confirm the log note `dns: <slug>.kucatoo.ai → <app>.fly.dev`
   and that `https://<slug>.kucatoo.ai` resolves + serves a cert.

## 6. Open decision — the slug format

The subdomain uses the current **slug** (`k-<12 hex>` → `k-3d94c00aecae.kucatoo.ai`),
which is unguessable but ugly. The earlier-discussed `client-000032001-<anti-guess>`
format is a **separate** change to `_unique_slug()` (affects new instances only —
slugs are immutable and baked into fly app names). Decide this before minting
public subdomains at scale, since it becomes the customer-facing URL.

## 7. Files

Control plane: `aliyun_dns.py` (new), `clients.py`, `routes_fly.py`;
tests `test_aliyun_dns.py` (new), `test_fly_terminate.py`.
