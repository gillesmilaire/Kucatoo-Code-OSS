# `*.kucatoo.ai` public subdomains via Alibaba DNS — implemented

Date: 2026-08-27 · Status: **implemented + verified** (cert issued on test
instances) · Product: Kucatoo-Code hosting.

## 1. Goal

Give every customer VM a public `<slug>.kucatoo.ai` hostname in addition to its
`.fly.dev` one. The `.fly.dev` URL always works; the `.kucatoo.ai` one is the
branded URL, with a fly-managed TLS cert (Let's Encrypt, RSA + ECDSA).

## 2. Why per-record, not a wildcard

Each VM is its own fly.io app, so a single `*.kucatoo.ai` CNAME can't point at
them all. We create a small set of DNS records **per VM**.

## 3. The actual flow (3 DNS records, not one)

fly.io's custom-domain cert requires **three** records per instance, returned by
the cert request as `dns_requirements`:

| Record | RR | Type | Value |
|---|---|---|---|
| Routing CNAME | `<slug>` | CNAME | `<token>.<app>.fly.dev` (fly's per-app token) |
| ACME challenge | `_acme-challenge.<slug>` | CNAME | `<slug>.kucatoo.ai.<token>.flydns.net` |
| Ownership TXT | `_fly-ownership.<slug>` | TXT | `app-<token>` |

These token values are **per-app** — fetched from fly, never hardcoded.

## 4. Code

- **`fly_client.add_certificate(app, hostname)`** — uses the **REST** Machines
  API `POST /apps/{app}/certificates/acme` (not GraphQL), returns the full
  response including `dns_requirements`. Fail-open (`{}`).
- **`aliyun_dns.py`** — `add_record(domain, rr, type, value)` (CNAME/TXT/A),
  `delete_record(id)`; RPC signature v1.0 (HMAC-SHA1), verified against the
  official `aliyun-python-sdk-core` (golden test).
- **Provision** (`routes_fly._provision_rest`) — after the app/machine/release,
  request the cert, read `dns_requirements`, and create all three records; return
  their record ids.
- **`clients.dns_record_id`** — stores a JSON array of the record ids (so sweep
  can delete all three).
- **Sweep** (`routes_fly._sweep_terminations`) — on destroy, parse the JSON list
  and delete every DNS record (`dns_cleanup` audit event).

**Fail-open throughout:** no keys / failed call = no DNS record, but provision
and destroy proceed unchanged (the `.fly.dev` URL always works).

## 5. Alibaba AccessKey setup (operator)

1. In the Alibaba console (the account that owns `kucatoo.ai` Cloud DNS), create
   a **RAM user** with only **`AliyunDNSFullAccess`** attached, then create an
   **AccessKey** for it.
2. Copy the **ID and secret together as a pair** — the secret is shown only once
   at creation.
3. Set on the control plane:

```
flyctl secrets set -a kucatoo-code `
  ALIBABA_ACCESS_KEY_ID=LTAI… `
  ALIBABA_ACCESS_KEY_SECRET=…
```

`FLY_APP_DOMAIN=kucatoo.ai` is already set.

> Leave the AccessKey's **Network Access Control off** — the control plane's
> fly.io egress IP changes on every deploy, so IP allow-listing would break DNS
> provisioning on the next deploy.

## 6. Troubleshooting (the failure signatures we hit)

| Symptom | Cause |
|---|---|
| `InvalidAccessKeyId.NotFound` ("access key is not found") | AccessKey ID invalid / wrong account / deleted RAM user |
| `Specified signature is not matched` | valid ID but the **secret is the wrong one** for that ID (mixed up a pair) |
| cert `Not verified` forever | missing the ownership TXT / ACME records (or DNS not yet propagated) |
| `addCertificate` GraphQL "missing required arguments" | used the old `input:` wrapper — now fixed to REST |

Cert issuance is **async**: after the records are correct, fly verifies and
issues within a few minutes. `flyctl certs list -a <app>` shows the state
(`Issued` when done); `flyctl certs check <hostname> -a <app>` re-triggers.

## 7. Slug format (decided)

`client-{32000 + id:09d}-{6 random lowercase letters}` (e.g.
`client-000032001-xkqmvz`) — sequential + readable, with a 6-letter CSPRNG
anti-guess suffix. Generated once, never changed.

## 8. Files

Control plane: `aliyun_dns.py`, `fly_client.py`, `routes_fly.py`, `clients.py`;
tests `test_aliyun_dns.py`, `test_fly_terminate.py`.
