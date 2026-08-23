# Custom (business) domains for client VMs — feature spec

Date: 2026-08-22 · Status: **spec (not implemented)** · Product: Kucatoo-Code hosting.

## 1. Goal

Let a paying client serve their provisioned VM from their own hostname
(`app.theirco.com`) instead of the auto-assigned `client-000032001.kucatoo.ai`.

- It is **additive**: the `.kucatoo.ai` and `.fly.dev` URLs keep working.
- It is a **confidence/premium feature**, not a cost-recovery line item.

## 2. Cost (why this is free to us and gated, not billed)

| Layer | Cost |
|---|---|
| fly.io custom domain + Let's Encrypt cert + shared IPv4 | $0 |
| Clerk Allowed-Origin entry (per domain) | $0 (config, not metered) |
| Customer's DNS | their own (already paid) |

→ No infra cost to pass through. Therefore it ships as a **tier-gated feature**,
not a Stripe add-on (see §6).

## 3. Tier gating

- **Micro / Basic** — no custom domain; auto subdomain only.
- **Plus / Pro** — custom domain included.

Enforced server-side: the domain set/verify endpoints 403 unless
`subscriber_limits.tier_of(row) in ("plus", "pro")`. The Settings UI hides the
section below Plus.

## 4. Data model (`clients.db`, `clients` table)

Add two columns (same `_CLIENTS_EXTRA_COLUMNS` migration pattern):

- `custom_domain TEXT` — the hostname, e.g. `app.theirco.com`; NULL = none.
- `custom_domain_status TEXT` — one of:
  - `none` (default / cleared)
  - `pending_dns` (saved; customer must add the DNS records)
  - `pending_cert` (cert requested; waiting on issuance/verification)
  - `active` (cert issued, domain live)
  - `failed` (validation/cert error)

The status is advisory for the UI; the authoritative truth is fly's cert state.

## 5. Server pieces

### 5.1 fly_client additions

`fly_client.add_certificate(app_name, hostname)` already exists. **Add** a
read-back so we can show status and detect when the customer's DNS verifies:

- `get_certificate(app_name, hostname) -> dict` — returns `{status, ...}`
  (issuance states: `issued`/`active` vs `issuing`/`waiting_on_dns` vs `failed`).
  Implementation: fly Machines/GraphQL `app.certificate` query (the same channel
  `add_certificate` uses).

### 5.2 Settings endpoints (Clerk-authenticated, same guard as `/api/settings/keys`)

| Route | Body | Behaviour |
|---|---|---|
| `GET /api/settings/domain` | — | returns `{custom_domain, status, records:{cname_target, acme_name, acme_value}}` |
| `POST /api/settings/domain` | `{domain}` | validate → tier-gate → save `pending_dns` → return the DNS records to add |
| `POST /api/settings/domain/verify` | — | call `get_certificate`; `active` on issued, else keep current status + latest error |
| `DELETE /api/settings/domain` | — | remove cert + clear `custom_domain`/`status` |

`cname_target` = `<fly_app>.fly.dev` (e.g. `kucatoo-client-000032001.fly.dev`).

### 5.3 Domain validation

- Lowercase, strip scheme/path, reject whitespace/ports.
- Must be a plausible hostname: `[a-z0-9-]+(\.[a-z0-9-]+)+`, length ≤ 253.
- Reject our own suffixes (`*.kucatoo.ai`, `*.kucatoo.com`, `*.fly.dev`) to avoid
  squatting/confusion.
- One domain per client (a second POST replaces the first, with a confirm).

### 5.4 DNS handoff (what the customer pastes)

The customer adds two records at their registrar/DNS host:

1. `app  CNAME  kucatoo-client-000032001.fly.dev`
2. `_acme-challenge.app  CNAME  <value fly returns>` (fly's DNS-01 verification)

The UI renders these two rows verbatim and a "Verify now" button (calls
`/verify`), which is honest: cert issuance is async and usually takes a minute
or two after DNS propagates.

## 6. Clerk step (free, but required)

The app is signed in via our Clerk instance. Clerk refuses to run on an
unlisted origin, so each custom domain must be added to that Clerk app's
**Allowed Origins** (and **Redirect URLs** if we use redirect sign-in).

- Preferred: script it in the `POST /api/settings/domain` handler via the Clerk
  Backend API (needs a `CLERK_SECRET_KEY` on Kucatoo-Code — today only the
  publishable key is used, so this is a new optional env).
- Fallback: manual one-line add in the Clerk dashboard per customer.

This is the one "hidden" step that would otherwise make the feature look broken.

## 7. Edge cases

- **Domain re-pointed to a different tenant** — the new owner must remove it from
  the old client first; `POST` on a client whose domain already exists elsewhere
  → 409. Enforced with a `clients` lookup on `custom_domain`.
- **Cert stuck / DNS wrong** — `status=failed` + the fly error surfaced in the UI.
- **Downgrade Plus → Basic with an active domain** — keep the domain working
  (never silently break a live site); just hide the *edit* UI below Plus. Removal
  is allowed but not forced.
- **Client cancelled / destroyed** — the cert dies with the app; no extra cleanup.
- **App name migration** — none: `custom_domain` is independent of the
  `client-…` slug, so the collision-free id scheme is untouched.

## 8. Out of scope (v1)

- Wildcard subdomains (`*.theirco.com`).
- Registrar/DNS API integration (we never touch their DNS; they paste records).
- Bundling TLS for apex domains without CNAME-flattening (document "use a
  subdomain like `app.`").

## 9. Rollout

1. `clients` columns + migration.
2. `fly_client.get_certificate`.
3. Settings endpoints + tier gate + validation.
4. Settings UI (hide below Plus; two-record handoff + verify button).
5. Clerk origin add (scripted if `CLERK_SECRET_KEY` set, else manual note).
6. Tests: validation, tier gate, status transitions, duplicate-domain 409.

## 10. Naming decision (for the auto subdomain, decided separately)

The auto slug is `client-{32000 + id:09d}` → `client-000032001` (ids 1–32000
reserved). This is presentational only; collision-freedom still comes from the
DB autoincrement id. Custom domain is the confidence feature — the number is
just a fallback the customer rarely sees once they set a domain.
