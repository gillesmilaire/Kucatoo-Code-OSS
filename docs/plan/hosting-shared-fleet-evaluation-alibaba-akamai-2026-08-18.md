# Hosting Shared-Fleet Evaluation — Alibaba Cloud vs Akamai vs Fly.io

**Date:** 2026-08-18
**Status:** research/decision document. Evaluation only — **no migration scheduled,
no code written**. Companion model: `docs/costs/shared-fleet-cog-model-2026-08-18.tsv`.
**Scope decisions (operator, 2026-08-18):** infra-only COG (model COGS caps stay
tracked separately per the roadmap); international regions first, mainland China
later; full Fly-vs-Alibaba-vs-Akamai evaluation with trigger-based adoption, no
immediate migration.
**Related:** `docs/plan/hosting-roadmap-2026-08-10.md` (stage 3 "shared host" is
deliberately deferred — this doc is the evaluation that decides when it flips on),
`docs/plan/hosting-plan-revision-draft.md` (verified fly yyz pricing),
`docs/explore/Ram-Sub-Account-Keys-Info.md` (Alibaba RAM/BSS research),
`docs/wiki/hosting.md` (measured tenant sizing).

---

## 0. Executive summary

1. **Fly today is already inside the 20–50% COG target for every tier**
   (19–26% at `yyz` list prices). Nothing needs to move for margin reasons now.
2. **The one place a shared fleet genuinely wins is trials + Micro.** A single
   Alibaba `u1` 8 GB host on a 1-year subscription ($36.49/mo all-in incl. disk)
   serves trial sandboxes at **$1.52/active slot — under the roadmap's <$2
   target** — and paid Micro at 14% COG / Basic at 16% COG. That is the stage-3
   trigger product: it only pays off once **concurrent active tenants > ~15**
   (below that, Fly's per-second billing is cheaper because an underfilled
   shared host is pure fixed cost).
3. **Akamai (Linode) is the strong second source, not the primary.** Best API
   ergonomics of the three, generous pooled transfer (5 TB on a $48 VM), free
   VPC/firewalls/LKE control plane — but per-tenant COG lands at $4.83/Basic
   (25%) vs Fly's $3.71–4.31 and Alibaba's $3.04. Two blockers to clear first:
   the **AUP anti-resell clause** (needs written clarification or partner
   signup) and **bare metal is discontinued** (Dedicated-VM ceiling only).
4. **Pro stays on Fly** ($12.08–12.68 = 25% — cheapest option anywhere,
   including Alibaba per-tenant at 34% and Akamai shared at 39%).
5. **"Entire server" end-state:** on both providers, big VMs beat bare metal on
   $/GB (Alibaba u1 ≈ $4.1/GB/mo yearly vs EBM $10.8/GB; Akamai shared $6/GB
   vs Dedicated $9/GB, no metal at all). Metal/dedicated hosts buy isolation,
   CPU SLA and compliance — not cheaper density. Scale-out is VM fleets +
   yearly commitments + (at ~$1–2k/mo spend) negotiated Alibaba Channel-Partner
   reseller margins.
6. **China later:** HK/Singapore regions need no ICP and serve the intl fleet;
   mainland regions require an ICP filing + Chinese entity and unlock the ¥
   promos (China-site accounts only). Cross-border traffic ($0.80/GB) is the
   design constraint that keeps each fleet region-local.

---

## 1. Baseline — Fly.io per-tenant economics (today, verified `yyz` USD)

From `hosting-plan-revision-draft.md` (live pricing pulled 2026-08-14/15):

| Tier | Cap | Volume default | Fly COG/mo | vs price | COG % |
|---|---|---|---|---|---|
| Micro | 256 MB | 1 GB | $2.32–2.92 | $12 | 19–24% |
| Basic | 512 MB | 2 GB (1 GB offered) | $3.71–4.31 | $19 | 20–23% |
| Plus | 1 GB | 3 GB | $6.50–7.10 | $29 | 22–24% |
| Pro | 2 GB | 5 GB | $12.08–12.68 | $49 | 25–26% |

(RAM $2.17/$3.56/$6.35/$11.93 + volume $0.15/GB/mo; suspended machine bills
volume-only.) **This is the bar** — any alternative must beat these numbers or
win on a different axis (trials, China latency, traffic, commitment discounts).

## 2. Provider cost tables (researched 2026-08-18)

### 2.1 Akamai Connected Cloud (Linode) — verified live from API v4

`GET https://api.linode.com/v4/linode/types` (public, machine-readable — usable
directly from a future `linode_client.py`). North-America/core-region USD;
Jakarta ≈ +20%, São Paulo ≈ +40% with separate transfer pools.

Shared CPU (G6): Nanode 1 GB $5 (1 vCPU, 25 GB, 1 TB) · 2 GB $12 · 4 GB $24 ·
**8 GB $48 (4 vCPU, 160 GB SSD, 5 TB)** · 16 GB $96 (6 vCPU, 320 GB, 8 TB) ·
32 GB $192 · 64 GB $384 · … · 192 GB $1,152. Hourly billing **caps at the
monthly price**.

Dedicated CPU: 4 GB $36 · 8 GB $72 · 16 GB $144 · 32 GB $288 · 64 GB $576 ·
128 GB $1,152 · 256 GB $2,304 (≈ $9/GB, 4–11 TB transfer). G7 ≈ +20%; **G8 is
hourly-only, uncapped, 0 TB transfer included — avoid for steady hosting**.
**Bare metal: discontinued** (no metal types in the live catalog).

Add-ons: backups ≈ 20% of plan price (8 GB → $10, 16 GB → $20; 4 slots,
14-day retention) · volumes $0.10/GB-mo · object storage $0.02/GB + $0.005/GB
egress (first 1 TB egress free, adds 1 TB to the transfer pool) · NodeBalancer
$10/mo · transfer overage **$0.005/GB** in core DCs · 1 public IPv4 included,
extras $2/mo (hourly-uncapped since 2026-07-01), **IPv6 free with a routed /64
or /56 per DC on request** · LKE control plane $0 (HA $60; LKE-Enterprise
$300) · VPCs, VLANs, Cloud Firewalls free.

### 2.2 Alibaba Cloud (international site, USD)

Prices from the international ECS price list (region-variant ≈ ±15%; Singapore
assumed for modeling) — **re-verify in the pricing calculator for the chosen
region at purchase time**. "Yearly" = per-month equivalent on a 1-year
subscription.

**Shared/economy e-instances (no CPU performance SLA):**
`e-c4m1.large` 2C/0.5 GB $2.51 ($2.13 yr) · `e-c2m1.large` 2C/1 GB $5.02
($4.27 yr) · `e-c1m1.large` 2C/2 GB $9.04 ($7.68 yr) · `e-c1m2.large` 2C/4 GB
$18.07 ($15.36 yr) · `e-c1m4.large` 2C/8 GB $40.17 ($34.14 yr) ·
`e-c1m4.xlarge` 4C/16 GB $80.33 ($68.54 yr).

**Dedicated-CPU u1/u2 (with SLA — the committed-fleet sweet spot):**
`u1-c1m4.large` 2C/8 GB $55.15 monthly, **$33.09 yearly** · `u1-c1m2.large`
2C/4 GB $26.08 yr · `u2a-c1m4.large` (AMD) 2C/8 GB $27.02 yr · `u2a-c1m2.large`
2C/4 GB $22.11 yr. ⚠️ u1/u2 size-by-region availability must be confirmed for
the target region.

**Disks/traffic/snapshots:** ESSD Entry $0.034/GB-mo subscription (the boot/data
disk for hosts) · EIP pay-by-traffic $0.076–0.081/GB (US/SG/EU; HK $0.153) —
EIPs created since 2024-12-17 bill via **CDT: 200 GB/month free per account**,
then tiered ≈ $0.118/GB (SG worked example — flag: verify current tier) ·
snapshots $0.0173/GB-mo · **cross-region/cross-border CDT ≈ $0.80/GB**.

**Dedicated end-state:** DDH smallest ≈ **$1,000–1,500/mo (unverified
estimate** — console-only pricing) · EBM bare metal from `ebmc5s.24xlarge`
96C/192 GB $2,081/mo subscription ($10.8/GB — *more* per GB than u1 VMs).

### 2.3 Options evaluated and excluded

| Option | Why excluded |
|---|---|
| **SWAS (Simple Application Server)** | Cheap ($19/2C-4GB incl. 4 TB) but **50 servers/account hard cap**, companion services discontinued 2025-07, no resize-to-ECS path without IP change, limited API. Wrong tool for a fleet. |
| **ECI (serverless containers)** | $0.0277/vCPU-hr + $0.0035/GiB-hr → a 0.5 vCPU/0.5 GiB pod ≈ **$6–9/mo per tenant** — 3–4× a shared VM. Burst-only tool. |
| **ACK Pro / managed k8s** | $0.09/cluster-hr ≈ $65/mo control plane (ACK Basic is $0). Only worth it if Docker-fleet ops get painful; LKE ($0 control plane) is the k8s escape hatch on the Akamai side. |
| **Akamai G8 / GPU plans** | Hourly-uncapped, 0 TB transfer — billing-risk profile wrong for always-on tenants. |
| **Akamai High Memory** | $2.50/GB looks attractive but tiny boot disks (20–40 GB) and 2-vCPU ceilings; wrong shape for a per-tenant-image fleet. |

## 3. Density & per-tenant COG model (**STAFF-ONLY — do not ship to customer docs**)

Full row-level model: `docs/costs/shared-fleet-cog-model-2026-08-18.tsv`.

### 3.1 Assumptions

- **Host overhead** (OS + Docker + Caddy/Traefik + agent + headroom): 768 MB on
  ≤8 GB hosts, 1.5 GB on ≥16 GB hosts. Image layers (slim 883 MB) are stored
  **once per host** — Docker overlayfs shares them; only per-tenant data
  (1–5 GB bind-mount) is additive.
- **Conservative density** = fill to each tier's *stated memory cap* with 15%
  headroom (no overcommit). Measured steady-state RSS is 250–400 MB
  (`wiki/hosting.md`), so realistic density is ~1.5–2× conservative — treated
  as upside, never planned on.
- **Traffic** = 10 GB/tenant/mo (SSE token streaming is bytes-light: 1 M tokens
  ≈ 4–6 MB; 10 GB is a generous cap). Akamai overage ≈ $0 inside pooled TBs;
  Alibaba CDT bills beyond the 200 GB/account free tier.
- No per-tenant IPv4 cost on shared hosts (subdomain routing via one wildcard
  proxy per host; one EIP/IP per VM).
- Backups: Akamai add-on included in COG; Alibaba = snapshots ($0.0173/GB on a
  100 GB host disk ≈ $1.73 — folded into the disk line).

### 3.2 Conservative results (per tenant, USD/mo)

| Host option | Fixed $/mo | Micro (24/VM) | Basic (12/VM) | Plus (6/VM) | Pro (3/VM) |
|---|---|---|---|---|---|
| **Akamai Shared 8 GB** (+backup) | $58 | $2.42 · 20.2% | $4.83 · 25.4% | $9.67 · 33.3% | $19.33 · 39.5% |
| **Akamai Shared 16 GB** (+backup) | $116 | $2.37 · 19.7% | $4.83 · 25.4% | $9.67 · 33.3% | $19.33 · 39.5% |
| **Alibaba u1-c1m4 8 GB yearly** (+100 GB ESSD Entry) | $36.49 | $1.72 · 14.3% | $3.04 · 16.0% | $6.08 · 21.0% | $12.16 · 24.8% |
| **Alibaba e-c1m4.xlarge 16 GB yearly** | $71.94 | $2.17 · 18.1% | $3.20 · 16.8% | $6.00 · 20.7% | $11.99 · 24.5% |
| **Alibaba u2a-c1m4 8 GB yearly** (AMD, verify region) | $30.42 | — | $2.54 · 13.3% | — | — |
| *Fly per-tenant (baseline)* | usage-based | *$2.32–2.92 · 19–24%* | *$3.71–4.31 · 20–23%* | *$6.50–7.10 · 22–24%* | *$12.08–12.68 · 25–26%* |

Per-tenant VMs (isolation tiers):

| Per-tenant VM | Fits | COG | vs price |
|---|---|---|---|
| Akamai Nanode 1 GB $5 | Basic | $5.00 | 26.3% ✓ |
| Akamai Nanode 1 GB $5 | Plus (tight — no headroom) | $5.00 | 17.2% ⚠️ |
| Akamai 4 GB $24 | Pro | $24.00 | 49.0% ✓ borderline |
| Alibaba e-c4m1 0.5 GB yearly (+disk) | Micro | ≈ $2.91 | 24.3% ✓ |
| Alibaba e-c2m1 1 GB yearly (+disk) | Basic | ≈ $5.05 | 26.6% ✓ (Fly beats it) |
| Alibaba e-c1m2 4 GB yearly (+disk) | Pro | ≈ $16.82 | 34.3% ✓ (Fly beats it) |

### 3.3 Realistic-density upside

At measured RSS (micro ≈ 300 MB, basic ≈ 450 MB) a u1 8 GB host holds ~19
basic or ~23 micro *at those actual footprints* → Basic COG $1.92 (10%),
Micro $1.59 (13%). This is upside only — plan capacity on §3.2, watch RSS via
the host agent, and treat the gap as the safety margin that absorbs noisy
neighbors.

### 3.4 Traffic notes

At 10 GB/tenant: Akamai 8 GB host with 24 micros = 240 GB ≪ 5 TB pool → $0.
Alibaba 24 tenants × 10 GB = 240 GB → 40 GB over CDT free ≈ $4.72 → $0.20/tenant
(included in §3.2 numbers). At 10× fleet scale (240 tenants ≈ 2.4 TB) Alibaba
traffic ≈ $260/mo vs $0 on Akamai pooled TBs — **traffic-heavy scale favors
Akamai hosts; compute-density scale favors Alibaba yearly.**

### 3.5 Trial sandbox economics (roadmap target: < $2/client)

| Design | Active trial COG | Parked (idle) trial COG |
|---|---|---|
| Alibaba shared u1 8 GB, 24 slots | **$1.52 ✓** | $0.14 (disk-only, `docker stop`) |
| Akamai Shared 8 GB, 24 slots | $2.42 ✗ ($2.00 w/o backups) | $0.20 |
| Fly active machine | $2.32 ✗ | **$0.15–0.30 ✓** (suspended = volume-only) |

**Trial decision rule:** below ~15 concurrent *active* trials, Fly's
suspend-when-idle is cheaper and already built; above ~15, the Alibaba shared
host amortizes to $1.52 and doubles as the paid-Micro/Basic host.

## 4. COG scorecard vs the 20–50% target (infra-only, conservative density)

| Tier | Price | Fly (today) | Akamai shared | Alibaba shared (yearly) | Verdict |
|---|---|---|---|---|---|
| Micro | $12 | 19–24% ✓ | 20.2% ✓ | **14.3% ✓✓** | Alibaba shared when >15 tenants; else Fly |
| Basic | $19 | 20–23% ✓ | 25.4% ✓ | **16.0% ✓✓** | same trigger |
| Plus | $29 | 22–24% ✓ | 33.3% ✓ | 21.0% ✓ | Fly (no reason to move); Alibaba equal at scale |
| Pro | $49 | **25–26% ✓✓** | 39.5% ✓ | 24.8% ✓ | **stays on Fly** |

Every cell is inside the 20–50% band at conservative density — the 20% floor is
a goal, not a constraint (Alibaba Micro/Basic legitimately land under it).

## 5. Scaling ladder with triggers (shared → micro-VM → dedicated)

| Stage | State | Trigger to enter | Action |
|---|---|---|---|
| **0 — now** | Fly per-tenant all tiers; COG 19–26% | — | nothing; hub overhead $42/mo unchanged in all stages |
| **1 — trial host** | 1× Alibaba u1 8 GB yearly (SG) | sustained **concurrent active trials > ~15** or projected trial spend > $37/mo on Fly | trials at $1.52/slot; `docker stop` parked trials (→ $0.14) |
| **2 — paid shared tier** | shared host for Micro/Basic | **paid Micro+Basic tenants > ~15** | bin-pack onto u1 hosts; Fly keeps Plus/Pro; buy yearly once a host stays > 60% full for a month |
| **3 — fleet** | 3+ hosts/region | **> 60 tenants or > 3 hosts per region** | yearly subs everywhere; u1 (SLA) hosts for Plus; 1× Akamai 8/16 GB host for traffic-heavy tenants; per-tenant Fly for noisy neighbors; request Akamai instance-cap raise early (new accounts cap at ~3–4); consider LKE/ACK Basic only if Docker ops hurt |
| **4 — dedicated end-state** | 500+ tenants | monthly infra spend ≈ **$1–2k** | negotiate **Alibaba Channel Partner** reseller margins (real discount spread; margins unpublished, offline negotiation); Akamai partner signup for written resale permission; DDH/EBM only for compliance/CPU-SLA whales (economics favor VM fleets: u1 $4.1/GB-yr vs EBM $10.8/GB) |
| **5 — China** | mainland presence | after international is stable | HK region first (no ICP, 30–80 ms to mainland); mainland regions only after **ICP filing + CN entity**; keep each fleet region-local (cross-border CDT $0.80/GB) |

Stage-1/2 break-even math: fixed u1 host $36.49 ÷ (Fly Micro $2.42 − shared
$1.72 margin on micros) ≈ 15 tenants — the recurring ">15" trigger.

## 6. Automation & maintenance API matrix (design notes for a future stage-3 build — no code yet)

| Capability | Akamai Linode API v4 | Alibaba OpenAPI | Maps to (existing pattern) |
|---|---|---|---|
| Create/resize/delete VM | `POST /linode/instances` (+`resize`, `rebuild`); hourly capped | ECS `RunInstances`/`ModifyInstanceSpec`/`DeleteInstance` | `fly_client.py` port pattern → `linode_client.py` / `aliyun_client.py` |
| First-boot config | cloud-init `user_data` + StackScripts | cloud-init AliYun datasource + user-data | golden host image (Debian + Docker + Caddy prebaked) |
| Tenant grouping | **tags** (API-native) | ECS tags + **resource groups** (per-client bills) | `clients.db` → add `host_vm`/`container_id` fields |
| Network isolation | Cloud Firewalls (free, API) + VPC (free) | security groups + VPC | one wildcard proxy per host |
| Fleet autoscale | — (manual/Terraform) | **ESS Auto Scaling** + launch templates | bin-packing agent decides; ESS optional |
| Cost visibility | per-linode usage | **BSS billing APIs** (`QueryInstanceBill` etc. — already researched in `Ram-Sub-Account-Keys-Info.md`) + tags | margin ledger |
| Monitoring | Longview free (10 clients) | CloudMonitor free tier + instance metadata | RSS watch for §3.3 density decisions |
| IaC | Terraform `linode/linode`, Pulumi, CLI | Terraform `aliyun/alicloud` (v1.26x), Pulumi, `aliyun` CLI, Python SDK v2 (matches our codebase) | bootstrap scripts, not hand-built VMs |
| In-place tier change | n/a (VM resize = reboot) | n/a | **shared hosts: `docker update --memory` = tier change with no VM reboot** — an ops win Fly can't match |

**Missing piece either way:** a small **Alibaba Cloud DNS API client** — the
wildcard `*.kucatoo.ai` → host-IP pattern kills per-tenant DNS calls (one
record per host, not per tenant) and closes the existing
`dns_cleanup_pending` gap from `routes_fly.py` termination. DNS-01 wildcard
cert on the proxy replaces Fly's per-hostname certs.

## 7. Risk register

1. **Akamai AUP anti-resell clause** ("may not … resell … without written
   permission") — get written clarification or partner-program signup **before**
   building paid tiers on Akamai. (Trials/internal first is a gray zone; ask.)
2. **Akamai pricing history:** +20% across compute (2023-04), add-ons moved to
   uncapped hourly (2026-07-01). Model on G6 monthly caps; never on G8 hourly.
3. **Akamai account caps:** new accounts limited to ~3–4 instances — request a
   raise via support ticket at stage 2, not stage 3.
4. **Alibaba e-instances have no CPU SLA** — fine for Micro/Basic (CPU mostly
   idle per `wiki/hosting.md`), never for Plus/Pro (use u1/u2 or Fly).
5. **CDT free tier is per account, not per EIP** — 200 GB is fleet-wide; at
   scale the bill arrives before expected.
6. **Alibaba subscription minimums:** 1 month; the modeled prices need 1-year
   commitments → only commit on hosts that stayed > 60% full for a month
   (stage-2 rule).
7. **Region variance:** international price list varies ±15% by region and
   e/u1 size availability differs (HK/SG carry e-c2m1/e-c4m1; u1 coverage must
   be confirmed) — re-run the pricing calculator for the exact region before
   purchase. Numbers flagged **estimate** in the TSV where not from a primary
   source.
8. **Shared-host OOM risk:** 256 MB micros need the slim image and light use
   (our own docs); enforce per-container memory caps + host swap + RSS alerts;
   never colocate full-image (torch) builds — image builds happen at build
   time only, off-host.
9. **Underfilled host = pure fixed cost** — the >15-tenant triggers exist to
   prevent committing $36.49/mo hosts for 4 tenants (Fly wins that regime).
10. **ICP** applies only to mainland regions (stage 5); HK/SG/intl exempt.

## 8. China later-stage plan (after international is stable)

- **Interim (stage 1–4):** SG primary, HK secondary — no ICP, 30–80 ms to
  mainland, e/u1 sizes available, DNS already on Alibaba Cloud DNS.
- **Mainland:** requires ICP filing (commercial license needs a mainland
  entity) via the Alibaba ICP portal; regions Beijing/Hangzhou/Shenzhen.
- **¥ promos are China-site-only** (e.g. ¥99/yr 2C/2GB e-instance, same-price
  renewal — needs a China-site account, RMB billing); international accounts
  can't buy them.
- **Keep fleets region-local:** cross-border CDT ≈ $0.80/GB — the pay-hub
  (Fly, intl) polls entitlements; tenants must not stream through a
  cross-region hop.

## 9. Partner / reseller programs (stage 4)

- **Alibaba Channel Partner Program:** Agency (commission), **Reseller
  (discounted consolidated invoice — the margin-spread model)**, Distributor
  (invitation-only). Margins unpublished, negotiated with a business manager;
  realistic trigger is ~$1–2k/mo spend. Works alongside per-client resource
  groups + tags for cost attribution.
- **Akamai partner program:** consolidated tiers (solutions providers /
  fulfillment / GSIs); pay-outs moved to upfront gross margin. One public
  data point ≈ up-to-15% margin (third-party — treat as anecdote). Also
  resolves the AUP issue (§7.1). No published margin schedule.

## 10. Recommendation & next actions (no migration now)

1. **Do nothing to paid tiers** — Fly is inside target on every tier and the
   stage-2 machinery is complete.
2. **Adopt the Alibaba shared host when the trial feature ships and concurrent
   active trials will exceed ~15** — u1-c1m4.large, 1-yr subscription,
   Singapore, 100 GB ESSD Entry; trials at $1.52, parked at $0.14, and it
   becomes the Micro/Basic host at stage 2 (14–16% COG).
3. **Before any Akamai spend:** written AUP clarification or partner signup;
   then use Akamai 8/16 GB shared hosts for traffic-heavy tenants and as the
   second source (different failure domain than Alibaba).
4. **Pro stays Fly** in every scenario evaluated.
5. **At purchase time:** re-verify region-specific Alibaba prices (price
   calculator) and u1 size availability; Akamai prices are API-verifiable
   (`GET /linode/types`) — wire that check into any future client.
6. **Design notes only (§6)** feed a later `hosting-shared-fleet`
   implementation plan: `aliyun_client.py`/`linode_client.py` port of
   `fly_client.py`, Alibaba DNS API client (wildcard), host agent + Caddy
   wildcard proxy, `clients.db` host/container fields — when stage 3 flips on.

---

## Appendix A — sources (retrieved 2026-08-18)

**Akamai:** api.linode.com/v4/linode/types (live verification) ·
akamai.com/cloud/pricing/north-america · techdocs.akamai.com/cloud-computing
(docs: billing, network-transfer, backups, VPC, cloud-firewalls, LKE HA,
cloud-init, plan-chooser) · akamai.com/blog/cloud/akamai-cloud-computing-price-update ·
techdocs.akamai.com/linode-api/changelog/july-1-2026 · registry.terraform.io/providers/linode/linode ·
pulumi.com/registry/packages/linode · akamai.com/legal/acceptable-use-policy ·
akamai.com/channel-partners · linode.com/community (account limits, bare-metal
removal).

**Alibaba:** alibabacloud.com/en/product/ecs-pricing-list/en ·
…/product/swas/pricing · …/help/en/eip/pay-as-you-go ·
…/help/en/cdt/internet-data-transfers · …/help/en/cdt/inter-region-data-transfers ·
…/help/en/ecs/block-storage-devices · …/help/en/ecs/snapshots-1 ·
…/help/en/ecs/user-guide/shared-instance-families ·
…/help/en/ecs/user-guide/burst-performance-instance-overview ·
…/help/en/eci/product-overview/elastic-container-instances ·
…/help/en/ack/…/ack-pro-cluster-billing · …/product/ecs-savings-plans ·
…/product/ebm · …/help/en/dedicated-host/product-overview/what-is-ddh ·
…/help/en/ram/use-cases/use-ram-to-create-and-authorize-resource-groups ·
github.com/aliyun/terraform-provider-alicloud · pulumi.com/registry/packages/alicloud ·
docs.cloud-init.io (AliYun datasource) · alibabacloud.com/en/icp ·
alibabacloud.com/en/partner/channel · aliyun.com/daily-act/ecs/99program ·
help.aliyun.com (SWAS end-of-sale notice).

## Appendix B — verified vs estimate flags

- **Verified (primary source, 2026-08-18):** all Akamai plan prices, transfer,
  overage, backup, volume/object-storage, NodeBalancer, reserved-IP, LKE
  prices (live API + pricing pages); Alibaba e/t6/u1/u2a instance prices, ESSD
  Entry, snapshot, EIP/CDT rates, EBM list floor (intl price list + billing
  docs); Fly `yyz` per-tier COG (repo doc, live-pulled 2026-08-14/15).
- **Estimates (labeled in the TSV `flags` column):** Alibaba region variance
  (±15%), CDT SG first-tier $0.118/GB (worked example), DDH $1,000–1,500/mo,
  Akamai Dedicated-8GB backup price ($10, interpolated), traffic-per-tenant
  10 GB/mo assumption, u1/u2a HK/SG size availability, partner margins.
