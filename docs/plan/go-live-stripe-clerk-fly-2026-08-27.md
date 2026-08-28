# Go-Live Runbook — Live Stripe · Live Clerk · Live fly (DNS)

Date: 2026-08-27 · Status: **ready to execute (human-only parts are flagged)**

Current state: Stripe **test mode**, Clerk **test mode**, fly apps **deployed** but
`pay.kucatoo.ai` **NXDOMAIN** and the control-plane↔hub wiring is **unset**.

## 0. What you must supply (human-only)

| Secret | Where it comes from |
|---|---|
| `sk_live_...` | Stripe dashboard → Developers → API keys (live) |
| `whsec_live_...` | Stripe webhook signing secret (created in step 3.4) |
| `pk_live_...` / `sk_live_...` (Clerk) | Clerk dashboard → production instance → API keys |
| 4 random tokens | generated below (`hook`, `coder`, `cloud`, `stores`) |

**Prerequisite (Stripe):** the Stripe account must be **activated** — business
details + bank account + identity verified in the Stripe dashboard. Live mode is
rejected until this is done. This is the one step I cannot do or verify for you.

**Prerequisite (Clerk):** a production Clerk instance exists (or the dev instance
is switched to **Live**). Production domains (`coder.kucatoo.ai`, `pay.kucatoo.ai`)
are added under its domain allow-list.

---

## 1. Generate the shared tokens (once)

```powershell
$py = "F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay\.venv\Scripts\python.exe"
& $py -c "import secrets; print('hook  ', secrets.token_urlsafe(32))"
& $py -c "import secrets; print('coder ', secrets.token_urlsafe(32))"
& $py -c "import secrets; print('cloud ', secrets.token_urlsafe(32))"
& $py -c "import secrets; print('stores', secrets.token_urlsafe(32))"
```

Save all four in your password manager. Usage:

- `hook`  → hub `DEPLOY_HOOK_TOKEN` **and** control plane `HOSTING_HOOK_TOKEN` (same value)
- `coder` → hub `ENTITLEMENT_API_KEYS` (`coder=<coder>`) **and** control plane `PAY_HUB_API_KEY`
- `cloud`, `stores` → hub `ENTITLEMENT_API_KEYS` only (future products)

Set the shell shorthands you'll reuse below:

```powershell
$fly   = "C:\Users\gille\.fly\bin\flyctl.exe"
$hook  = "<hook-token>"
$coder = "<coder-token>"
$cloud = "<cloud-token>"
$stores= "<stores-token>"
```

---

## 2. DNS — make `pay.kucatoo.ai` resolve (no billable risk)

`coder.kucatoo.ai` already → `kucatoo-code.fly.dev`. The hub needs its own.

**2.1** In the Alibaba Cloud DNS console (the account owning `kucatoo.ai`), add:

| Type | Host | Value |
|---|---|---|
| CNAME | `pay` | `kucatoo-pay.fly.dev` |

(Client VMs need no manual records — `*.kucatoo.ai` subdomains are auto-created
per-VM by the control plane, see `docs/plan/alibaba-subdomains-2026-08-25.md`.)

**2.2** Request + verify the TLS cert on the hub app:

```powershell
& $fly certs add pay.kucatoo.ai -a kucatoo-pay
& $fly certs list -a kucatoo-pay          # wait until "Issued" (a few minutes)
```

**2.3** Confirm propagation:

```powershell
Resolve-DnsName pay.kucatoo.ai            # → kucatoo-pay.fly.dev → fly.io IP
```

---

## 3. Stripe → live

### 3.0 Verify the account is activated (API-checked, dashboard-performed)

```powershell
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay
$env:STRIPE_LIVE_KEY = "sk_live_..."
.\.venv\Scripts\python.exe scripts\stripe_live_cutover.py check
```

Expect `charges_enabled: True` + `payouts_enabled: True`. If not, complete
business verification in the Stripe dashboard first — this is the one Stripe
step no API call can perform.

### 3.1 Mint the live prices (idempotent)

```powershell
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay
$env:STRIPE_SECRET_KEY = "sk_live_..."     # live key, this run only
.\.venv\Scripts\python.exe scripts\stripe_cutover.py
```

It prints the three live price maps **and a copy-paste `flyctl secrets set`
command** with the maps already filled in. It also writes `live_price_maps.json`.

### 3.2 Set the hub secrets (live)

Use the command `stripe_cutover.py` printed, OR assemble it yourself:

```powershell
& $fly secrets set -a kucatoo-pay `
  ENVIRONMENT=production `
  STARTER_MODE=1 `
  DATABASE_URL=sqlite:////data/starter.db `
  STRIPE_SECRET_KEY=sk_live_... `
  STRIPE_WEBHOOK_SECRET=whsec_live_... `
  STRIPE_API_VERSION=2026-07-29.dahlia `
  ENTITLEMENT_API_KEYS="coder=$coder,cloud=$cloud,stores=$stores" `
  ALLOWED_ORIGINS="https://coder.kucatoo.ai,https://pay.kucatoo.ai" `
  DEPLOY_HOOK_URL=https://coder.kucatoo.ai `
  DEPLOY_HOOK_TOKEN=$hook `
  PRODUCT_PRICES='<from step 3.1>' `
  BANDWIDTH_PRICES='<from step 3.1>' `
  STORAGE_PRICES='<from step 3.1>'
```

### 3.3 (Optional but recommended) Transactional email

Google Workspace App Password:

```powershell
& $fly secrets set -a kucatoo-pay `
  MAIL_SMTP_HOST=smtp.gmail.com `
  MAIL_SMTP_PORT=587 `
  MAIL_USERNAME=you@kucatoo.ai `
  MAIL_PASSWORD='<app-password>' `
  MAIL_FROM="Kucatoo <you@kucatoo.ai>"
```

Unset → the mailer logs instead of sending; checkout still works.

### 3.4 Create the live webhook via the API (no dashboard click)

```powershell
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay
$env:STRIPE_LIVE_KEY = "sk_live_..."
.\.venv\Scripts\python.exe scripts\stripe_live_cutover.py webhook `
    --url https://pay.kucatoo.ai/webhooks/stripe
```

It subscribes the seven events the hub handles and prints the `whsec_...`
signing secret **once** — save it, then:

```powershell
& $fly secrets set -a kucatoo-pay STRIPE_WEBHOOK_SECRET=whsec_...
```

> The signing secret is only returned at creation. If the endpoint already
> exists, the script tells you; delete it in the dashboard and re-run to mint a
> fresh secret (then update the hub secret).

> **Alternative to 3.1:** if your test-mode catalog is the source of truth for
> items *outside* the hardcoded pricing table, mirror everything with
> `stripe_live_cutover.py clone` (idempotent, `--dry-run` to preview). Otherwise
> prefer `stripe_cutover.py` — its pricing table is deterministic.

### 3.5 Deploy the hub

```powershell
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay
& $fly deploy -a kucatoo-pay
& (Invoke-WebRequest https://pay.kucatoo.ai/healthz).Content     # expect 200/ok
```

---

## 4. Clerk → live + wire control plane ↔ hub

### 4.1 Set live Clerk + hub wiring on the control plane

```powershell
& $fly secrets set -a kucatoo-code `
  CLERK_SECRET_KEY=sk_live_... `
  CLERK_PUBLISHABLE_KEY=pk_live_... `
  VITE_CLERK_PUBLISHABLE_KEY=pk_live_... `
  PAY_HUB_URL=https://pay.kucatoo.ai `
  PAY_HUB_API_KEY=$coder `
  PAY_HUB_PRODUCT=coder `
  HOSTING_HOOK_TOKEN=$hook
```

> `CLERK_REQUIRE_SIGNIN` — leave unset/`false` if you want anonymous guest
> trials; set `true` when Clerk becomes authoritative for paid sign-in.

> The control plane's own `STRIPE_SECRET_KEY`/`STRIPE_PRICE_ID` are the **legacy
> direct-Stripe reseller path** (`routes_billing.py`), superseded by the hub.
> Leave them unset — the active checkout/manage/change flow uses
> `PAY_HUB_URL`/`PAY_HUB_API_KEY`. (Already-set values: `FLY_API_TOKEN`,
> `FLY_APP_DOMAIN=kucatoo.ai`, `ALIBABA_ACCESS_KEY_ID/SECRET`, provider keys.)

### 4.2 Deploy the control plane

```powershell
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev
& $fly deploy -a kucatoo-code
```

---

## 5. End-to-end verification (live mode, real charges)

1. **Hub up** — `https://pay.kucatoo.ai/healthz` → ok; `/` renders the help page.
2. **Control plane up** — `https://coder.kucatoo.ai` loads; Clerk sign-in works.
3. **Buy a real Micro sub** with your own card (≈$12), then confirm:
   - Stripe dashboard shows the live subscription + `checkout.session.completed`.
   - Hub grants the entitlement; `POST /v1/entitlements` (Bearer `$coder`) returns `entitled: true`.
   - Hub fires the provision hook → control plane `/api/hosting/hook` → VM provisions; `https://client-....kucatoo.ai` resolves with an `Issued` cert.
4. **Upgrade/downgrade** via the portal; confirm the `change` hook re-shapes the VM.
5. **Cancel** → confirm the revoke hook enters the 1-week grace (VM stays up, `pending_deletion`).
6. **Refund** the test charge when done (Stripe dashboard → refund), so you're not paying yourself.

---

## 6. Rollback

Everything is env-driven — roll back by reverting secrets and re-deploying:

```powershell
# back to test Stripe on the hub
& $fly secrets set -a kucatoo-pay STRIPE_SECRET_KEY=sk_test_... STRIPE_WEBHOOK_SECRET=whsec_...
# back to test Clerk on the control plane
& $fly secrets set -a kucatoo-code CLERK_SECRET_KEY=sk_test_... VITE_CLERK_PUBLISHABLE_KEY=pk_test_...
# re-deploy both
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay; & $fly deploy -a kucatoo-pay
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev;            & $fly deploy -a kucatoo-code
```

(The DNS CNAME for `pay.kucatoo.ai` is harmless in test mode; leave it.)

---

## Key facts this runbook relies on

- Hub Stripe webhook: `POST /webhooks/stripe` (path for the dashboard URL).
- Hub health: `GET /healthz`.
- Entitlement poll: `POST /v1/entitlements` (Bearer per-product key).
- Provision hook: hub → control plane `POST /api/hosting/hook`
  (`Authorization: Bearer <DEPLOY_HOOK_TOKEN>` = control plane `HOSTING_HOOK_TOKEN`).
- `ENTITLEMENT_API_KEYS` format: `coder=<key>,cloud=<key>,stores=<key>`.
