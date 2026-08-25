# Empty (self-managed) instances + factory reset — feature spec

Date: 2026-08-25 · Status: **spec (not implemented)** · Product: Kucatoo-Code hosting.

## 1. Problem — the support boundary

Customers want to run open-source harnesses (DeepSeek harness, Kimi Code,
Qwen Code) and standalone apps (MiniMax, ZCode) on their hosted VM. If they
install those on their **managed Kucatoo-Code instance**, two things go wrong:

1. **Breakage is ambiguous.** A bad `pip install` / `npm i -g` / config change
   can take the harness down, and the customer can't tell whether Kucatoo broke
   or *their own install* broke. They blame Kucatoo; Kucatoo has to debug
   someone else's software.
2. **The managed experience degrades.** Extra daemons, port conflicts, and
   global packages can destabilize the harness we are actually responsible for.

The fix is a hard boundary, not a warning message:

| Instance | Software owner | Support contract |
|---|---|---|
| **Kucatoo-Code** (today's product) | Kucatoo | Managed — we fix it. |
| **Empty instance** (new product) | Customer | Self-managed — we keep the VM *up*; the software on it is yours. |

Open-source harnesses are "clone + install", so an empty instance with the
standard plumbing is all they need — **no app-catalog feature is required for
v1** (a curated installer is a later nicety, not a prerequisite).

## 2. The two deliverables

This spec covers two related pieces; either could ship independently:

- **A — Empty instances.** A new purchasable product: a clean Linux VM with
  the same plumbing as a Kucatoo-Code instance (auth, BYOK keys, egress meter,
  token), but **no harness**. The customer installs whatever they want.
- **B — Factory reset.** A "re-provision fresh from the clean image" action,
  available on **both** empty and managed instances. It is the self-service
  recovery path for a broken instance (customer-installed software on an empty
  instance, or a corrupted managed instance), and it also *enforces* the support
  boundary: "if it's broken, reset it" replaces "Kucatoo must fix it."

B is useful even before A ships (a managed instance that got into a bad state
can be reset to a known-good image).

## 3. Support-contract framing (the non-code deliverable)

This is as important as the code. The contract must be stated **in the UI at
purchase time and on the instance row**, so the customer opts into it knowingly.

- **Kucatoo-Code (managed):** Kucatoo owns the harness and fixes bugs. If the
  customer installs extra software on it, that is **unsupported** and can break
  the harness; recovery = factory reset.
- **Empty (self-managed):** Kucatoo guarantees the VM is **provisioned,
  reachable, and running** (machine up, DNS resolving, metering working). The
  customer owns everything installed on it — its correctness, its data, its
  config. Recovery from breakage = factory reset. No Kucatoo debugging of
  third-party apps.

Suggested copy (short form, shown on the empty-instance row):

> Self-managed instance. Kucatoo keeps this VM running and reachable. Software
> you install here is your responsibility — if it breaks, use **Factory reset**.

## 4. Product & pricing (decisions needed)

- **Hub product key:** add `kucatoo-apps` (the `kucatoo-cloud` placeholder
  already exists in `PRODUCTS` if we prefer to reuse it). Each empty instance is
  one Stripe subscription, exactly like the current multi-instance model.
- **Pricing:** two options —
  - **(a) same tier ladder** (Micro/Basic/Plus/Pro) — simplest, reuses the
    catalog, but "Plus/Pro" bundles Flash/Pro model access that an empty
    instance can't meaningfully consume.
  - **(b) a flat "VM size" ladder** (memory/CPU only, no model entitlements) —
    cleaner semantics for a VM you bring your own software to.
  → **Decision for the operator.** (b) is the better long-term fit; (a) is the
  faster ship.
- **Billing identity:** same as today — sign-in email = billing email; one
  subscription per instance; upgrade/downgrade/cancel/grace/sweep all reused.

## 5. The empty-instance image

New build flavor (alongside the existing `slim`/`full` harness images),
`kucatoo-code:blank` (working name), containing:

- The **standard VM plumbing** (extract/reuse from `_client_env()`):
  - Clerk keys / caps (the same env contract the harness consumes).
  - **BYOK provider keys** (DEEPSEEK/KIMI/GLM/MINIMAX/QWEN/…), so the apps the
    customer installs can pick up their keys as env vars without re-entering them.
  - The minted `API_TOKEN`.
  - The **egress meter + query gates** (bandwidth cap still applies — an empty
    instance can still pull large models/assets).
- A minimal **landing page** (the instance's URL answers with "self-managed
  instance" + quick-start), and/or SSH.
- **No harness** — no `model_harness`, no agent, no chat, no Files tab.

Decision: how the customer reaches a shell (SSH keys? a minimal web terminal? a
"connect" button that drops them into a shell session?). V1 suggestion: **SSH +
env-var dump** (simplest, and third-party apps are CLI-first anyway).

## 6. Provisioning changes

- `clients` row gains a `flavor` column: `coder` (default, managed) vs `apps`
  (empty). The provisioning path is unchanged otherwise.
- `run_provision` (and the `change` hook) select the image from `flavor`:
  - `coder` → `SLIM_IMAGE` / `FULL_IMAGE` (as today).
  - `apps` → `BLANK_IMAGE` (pinned digest, rebuilt/pinned like the others).
- Tier change / re-provision on an `apps` instance must **not** accidentally
  swap it back to a harness image (and vice versa) — `flavor` is authoritative.

## 7. Factory reset semantics

A reset recreates the machine from the **clean image for that flavor**:

- **Clears** the ephemeral image root (global `pip`/`npm` installs, stray
  config) — this is most of what "broke" an empty instance.
- **Keeps the volume** (customer files) by default, so data isn't lost.
- Optional **"wipe data too"** behind a second confirm (full factory reset).

Flow (reuse existing pieces):

1. Back up the volume first (reuse `_backup_client_volume` — same "no verified
   backup → no destroy" discipline), or skip when the operator overrides.
2. Destroy + recreate the machine from `flavor`'s clean image (same app name,
   same volume, same IP/DNS).
3. Audit to `deployment_events` (`factory_reset`).

Route: `POST /api/instances/<id>/reset` (Clerk-scoped, customer) — and the
existing operator Sites tab gets the same button.

## 8. Data model (`clients.db`)

Add (same `_CLIENTS_EXTRA_COLUMNS` migration pattern):

- `flavor TEXT` — `coder` | `apps` (default `coder`).
- (Optional) `support_level TEXT` — `managed` | `self_managed`, derived from
  `flavor`; store explicitly only if we later allow per-instance override.

## 9. UI

- **Checkout:** a second "product" card ("Empty instance / bring your own apps")
  alongside "Kucatoo-Code".
- **My instances:** a `flavor`/type column ("Kucatoo-Code" vs "Apps"), the
  support-contract line (§3), and a **Factory reset** action per row.
- **Sites tab (operator):** the same reset action + a flavor filter.

## 10. Cross-cutting implications

- **BYOK** — injected on empty instances too (the apps need the customer's keys).
- **Metering/bandwidth** — still applies; the egress meter rides in the blank image.
- **Backup** — an empty instance has no Files-tab local backup; the operator-side
  **termination backup** (volume pull) still covers it on destroy/reset.
- **Custom domains** — unchanged; an empty instance can have one like any other.
- **Cancel → grace → sweep** — unchanged lifecycle, `flavor`-agnostic.

## 11. Edge cases

- **Reset while `pending_deletion`** — allow it only to a clean state, or forbid
  and require the customer to re-buy; decide in rollout. (Simplest: reset is
  disabled during the grace window.)
- **`apps` instance loses BYOK keys** — reset restores them from the stored
  `user_keys` record; never blank.
- **A managed instance gets factory-reset** — it comes back as a *blank managed*
  instance (harness re-provisioned fresh), losing any in-VM customizations —
  state this clearly in the confirm.
- **Image digest drift** — `BLANK_IMAGE` must be pinned exactly like
  `SLIM_IMAGE`/`FULL_IMAGE` (unique timestamp tags), or resets redeploy stale code.

## 12. Out of scope (v1)

- A curated **app catalog** with one-click install (empty instance is BYO; a
  "install Qwen Code" helper script is a nice-to-have later).
- Kucatoo hosting/patching MiniMax or ZCode (those are standalone binaries the
  customer installs; we only provide the VM).
- Per-app isolation/containers *within* one empty instance.
- Web IDE for empty instances beyond the minimal landing page.

## 13. Rollout (suggested order)

1. Build + pin `kucatoo-code:blank` image (reuse the `slim` Dockerfile path,
   strip the harness).
2. Hub: add `kucatoo-apps` product + prices (decide §4).
3. `clients.flavor` + migration; `ensure_client`/`run_provision`/`change` honor it.
4. Factory reset endpoint (`reset` → backup → recreate-from-clean-image).
5. UI: checkout card, instance type, support copy, reset button.
6. Tests: flavor persistence, image selection, reset keeps volume, reset audits,
   `apps`-vs-`coder` image swap guard.

## 14. Open decisions (operator)

1. **Product name:** `kucatoo-apps` vs `kucatoo-cloud` vs a fresh name.
2. **Pricing model:** same tier ladder vs a flat VM-size ladder (§4).
3. **Shell access:** SSH vs a minimal web terminal vs both (§5).
4. **Reset during grace window:** allow or forbid (§11).
5. **Order:** ship factory reset (B) first as a small standalone win, then empty
   instances (A)? Recommended — B is smaller and useful immediately.
