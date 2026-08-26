# Instance display names — feature spec

Date: 2026-08-25 · Status: **implemented (not yet deployed)** · Product: Kucatoo-Code hosting.

## 1. Problem

A customer's instances are identified only by their technical slug / fly app
name (`kucatoo-k-3d94c00aecae`), which is meaningless to the customer (and to
the operator who needs to map it to a client). One string was doing two
opposite jobs — unguessable identifier *and* human label.

## 2. The split

| Identifier | Job | Example | Rules |
|---|---|---|---|
| **Slug** (technical) | DNS/app name, unique, unguessable | `k-3d94c00aecae` (→ `client-000032001-xyz` later) | never shown as "the name", never changed |
| **Display name** (human) | what the customer and operator call it | `Acme storefront` | customer-set, editable, sanitized, unique per customer |

## 3. Data model (`clients.db`)

Add `display_name TEXT` to `clients` (via the existing `_CLIENTS_EXTRA_COLUMNS`
migration + `_CLIENTS_MULTI_SCHEMA` rebuild). Never blank: `ensure_client`
mints a memorable default word-pair when the customer doesn't name it.

## 4. Validation (the "no problematic characters" rule)

`sanitize_display_name()` in `clients.py`:

1. Control chars (incl. newline/tab/NUL/DEL) → become spaces.
2. Format chars (Unicode `Cf`: zero-width, bidi marks, BOM) → removed.
3. Whitespace collapses to single spaces, trimmed.
4. Length capped at 60.
5. Remaining chars must be letters/digits/space plus ` -_.'&(),/#@+` — nothing
   hard to handle programmatically (no quotes, backslashes, brackets, colons,
   emoji, `<script>` vectors).

## 5. Uniqueness (the "no two identical names" rule)

`display_name_taken(email, name)` — **per customer** (same billing email),
**case-insensitive** (`LOWER(display_name)`), with an `exclude_sub_id` escape
hatch for renames. Two different customers may both name an instance "Store".

## 6. Default name generator

`_default_display_name(email)` → `adjective-noun` (e.g. `calm-otter`), deduped
within the customer by appending `-2`, `-3`, … . Used only when the customer
didn't supply a name.

## 7. Naming flow (create → grant)

The name rides the existing checkout-metadata thread (exactly like
`plan`/`bandwidth`/`storage_gb`):

```
/api/instances/create (sanitize + uniqueness-check)
  → pay_hub.checkout_url(display_name=…)
  → hub /api/checkout → Stripe session + subscription metadata "display_name"
  → checkout.session.completed webhook
  → hub notify_grant(display_name=…)
  → control plane /api/hosting/hook (grant)
  → ensure_client(display_name=…)  [default word-pair when blank/invalid]
```

## 8. Endpoints

| Route | Behaviour |
|---|---|
| `POST /api/instances/create` | accepts `display_name`; sanitizes + rejects a per-customer duplicate (409) |
| `GET /api/instances` | returns `display_name`, `subscription_id`, `id` alongside the existing fields |
| `POST /api/instances/rename` | `{subscription_id, display_name}` — sanitize + uniqueness (excluding self) + update |

## 9. UI surfaces

- **"My instances"** — `display_name` is the primary (bold) cell; slug/URL are
  secondary; search matches the name; a **Rename** button per row.
- **Create dialog** — an optional name field above the tier buttons.

## 10. Remaining (follow-ups)

- Operator **Sites tab** (`/api/fly/apps`) still lists fly apps without a
  display-name join — worth adding `display_name` + customer email there.
- The public-subdomain slug rename (`client-000032001-xyz`) is a separate,
  later decision (see the `*.kucatoo.ai` subdomain work).

## 11. Files touched

Control plane: `clients.py`, `pay_hub.py`, `routes_fly.py`, `routes_hosting.py`,
`static/js/app.js`; tests `test_display_name.py`, `test_hosting_hook.py`,
`test_routes_structure.py`.

Hub: `schemas.py`, `stripe_client.py`, `routers/checkout.py`,
`routers/webhooks.py`, `provision_hook.py`.
