# Hosting: VM Tiers, Sites-tab Deploy Options, Lifecycle, and Provider Links

Date: 2026-08-11
Status: phase 1 done (2026-08-11) — §1 docs, §5 provider links and the
schema/migration (step 3) are implemented; §2 tier picker, §3 up/downgrade
and §4 termination are pending
Related: `docs/plan/hosting-roadmap-2026-08-10.md`

This plan covers five connected pieces:

1. Documenting micro-VM specs (help + wiki)
2. Sites tab: choosing deployment parameters (tier) per client
3. Upgrade / downgrade of a deployed client VM
4. Terminating a customer site, with safeguards
5. Settings page: provider plan / API-key links

---

## 1. VM tier specifications (documentation)

Done 2026-08-11: customer-facing version as `templates/help.html` section
19 ("Hosting tiers" + TOC entry + `.help-table` styles), operator-facing
version as `docs/wiki/hosting.md` (linked from `INDEX.md`; the
`architecture.md` clients.db row updated to match the new schema).

Measured facts (2026-08-11, this repo):

- Local `venv` = **1.4 GB** (Windows wheels; full build incl. torch/sentence-transformers lands ~2.5–3 GB in a Linux container).
- `data/` = **< 1 MB** (SQLite DBs + JSONL logs grow slowly; the client workspace is the real growth variable).
- No local model inference — CPU is mostly idle; **memory is the binding constraint**.
- Heavy optional deps: `sentence-transformers`+torch (~2 GB), `chromadb`+`onnxruntime`. A "slim" requirements set (remote or keyword embeddings) installs in ~600–800 MB.

Tier table to publish:

| Tier | fly.io size | RAM | Volume | Build | Indicative cost | Fits |
|---|---|---|---|---|---|---|
| **Basic** | shared-cpu-1x | 512 MB | 3 GB | slim (no torch) | ~$2/mo | BYOK chat, agents, TTS via provider APIs |
| **Plus** | shared-cpu-1x | 1 GB | 8 GB | full (local embeddings) | ~$5–6/mo | semantic memory recall offline |
| **Pro** (later) | shared-cpu-2x | 2 GB | 10 GB | full | ~$10–12/mo | heavy multi-agent / teams usage |

Rules to state plainly:

- pip installs happen at **image build time only** — never on the VM (512 MB OOMs on builds). This matches fly.io's build-once/deploy-many model.
- 512 MB serves steady-state fine (RSS ~250–400 MB); it OOMs only if torch is loaded → torch must stay out of the Basic image.
- Volumes can be extended upward without rebuild (`fly volumes extend`); RAM/CPU changes require a machine update (see §3).

**Where it goes:** both — a customer-facing short version in `templates/help.html` (Hosting tiers section) and the operator-facing detailed version in the wiki (`docs/wiki/architecture.md` or a new `docs/wiki/hosting.md`). The wiki version keeps the measured numbers and the slim/full build definition; help.html gets the tier table and "what tier do I need" guidance only.

---

## 2. Sites tab: deployment parameters per client

Current state: the Sites tab can provision a client VM on fly.io (one size) and lists/destroys apps.

Change deploy from one-size to **tier-selected**:

- Deploy dialog gets a **tier picker** (Basic / Plus; Pro hidden until defined) showing the table from §1 with live fly.io pricing.
- Selection maps to concrete fly parameters: `vm.size` (shared-cpu-1x), `memory_mb` (512/1024), volume size (3/8 GB), and **which Docker image tag** to deploy (`kucatoo-code:slim` vs `kucatoo-code:full`) — the slim/full split is a build-time decision, so the tier picker is really picking (image, memory, volume).
- The chosen tier is persisted in `clients.db` (`clients` table: add `tier`, `vm_size`, `memory_mb`, `volume_gb` columns) so upgrade/downgrade (§3) and billing proration know the current state.
- Guard: deploy is blocked unless the client has an active Stripe subscription for the matching price (Basic price exists: `price_1U2vnzLHj4B38tEsPP2oHvnH`; Plus price to be created in Stripe when the tier launches). Decision 2026-08-11: **Plus is shown in the picker but deploy is gated until `STRIPE_PRICE_ID_PLUS` is set** (env-driven; no code change needed at launch). Pro stays hidden like today.

Open decision: two Docker images (slim/full) vs one image with a runtime flag. Two images is simpler to reason about and keeps torch out of Basic entirely — recommended. Resolved 2026-08-11: **two tagged images**; the build mechanism (one Dockerfile + build arg vs two Dockerfiles) is picked at implementation.

---

## 3. Upgrade / downgrade

Two distinct mechanisms, both exposed in the Sites tab per client row:

- **RAM/CPU/volume change (same build):** `fly machines update --vm-memory` + `fly volumes extend`. Volume **shrink is not supported** by fly.io — downgrade of disk requires a new volume + data copy, so v1: volume is extend-only; downgrades adjust RAM/CPU only. Document this.
- **Build change (slim ↔ full):** redeploy the app with the other image tag. State lives on the volume, so a redeploy keeps data; brief downtime (~30–60 s) — warn in the UI.

Flow:

1. Operator picks new tier → confirmation dialog shows what changes (memory, disk, image, monthly delta) and the volume-shrink caveat.
2. Stripe subscription is updated first (proration on); only on success do we touch fly.io. If the fly call fails, the Stripe change is reverted and the error surfaced — never leave billing and infra disagreeing silently.
3. `clients.db` tier fields updated; the change is logged (who/when/old→new) to a `deployment_events` table so we have an audit trail.
4. Post-change health check: poll the app's `/api/health` (or equivalent) until 200 or timeout; report in the Sites tab.

---

## 4. Terminating a customer site — with safeguards

Termination destroys customer data. Safeguards, in order:

1. **Pre-checks:** only allowed when subscription is cancelled/expired (Stripe status not active/trialing) OR operator explicitly overrides with a reason. Active-subscription termination requires typing the subdomain + a written reason.
2. **Backup first, always:** before any destroy, trigger a Drive backup of the client VM's data dir to the client's Drive folder, and verify the upload completed. No verified backup → no destroy (override requires the written reason). Mechanism decided 2026-08-11: the Files-tab pipeline is sandboxed to the local workspace and cannot reach a client volume, so the backup is an **operator-side fly-ssh pull** — `flyctl ssh console -a <app> -C "tar czf - -C /data ."` streamed to a temp file, then uploaded via the existing Drive upload code. Nothing is added to the client app; the VM must be running (start it first if suspended).
3. **Two-step confirm:** dialog 1 states exactly what will be destroyed (app name, volume, subdomain) and that it is irreversible; dialog 2 requires typing the app name.
4. **Soft-delete window (recommended, cheap):** `fly apps suspend` (or scale to 0) for 7 days before `fly apps destroy`. A "pending deletion" state in `clients.db` with `deletion_scheduled_at`; a daily job destroys apps past the window. This gives an undo path for mistakes and billing disputes.
5. **Audit:** every termination (and near-termination) logged to `deployment_events` with operator identity, reason, backup URL, timestamps.
6. **Post-destroy cleanup:** remove subdomain DNS record (Alibaba DNS), mark `clients.status='terminated'`, keep the row (never delete the billing/audit record).

Immediate-destroy path stays available for accidental/test resources (the current "destroy" button), but only for apps with no client row attached.

---

## 5. Settings page: provider plan & API-key links

Done 2026-08-11: `_PROVIDER_LINKS` in `routes_settings.py` ships the link
pair per provider in the `/api/settings/keys` payload; the cards render
"Get a key ↗" / "Manage plan ↗" (new tab, `rel="noopener"`; one link when
plan lives on the same console). Also shipped: the owner-only "Operator
dashboards" block (Fly.io / Stripe / Clerk), gated on `ROLE_OWNER`.

Add a "Get a key / manage plan" link pair to each provider card in `templates/settings.html`. URLs from the operator's own bookmarks (2026-08-11):

| Provider | Models | API keys / console | Plan / billing |
|---|---|---|---|
| Kimi (Moonshot) | k3, k3-256k, kimi-for-coding, kimi-for-coding-highspeed | https://platform.kimi.com/console/api-keys | https://www.kimi.com/code/console |
| DeepSeek | deepseek-v4-pro, deepseek-v4-flash | https://platform.deepseek.com/usage | (same console) |
| GLM (Z.ai) | glm-5.2 | https://z.ai/manage-apikey/coding-plan/personal/usage | (same console) |
| Qwen (Alibaba ModelStudio / Bailian) | qwen3.7-max, qwen3.8-max | https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=plan#/efm/subscription/overview | https://modelstudio.console.alibabacloud.com/ap-southeast-1?tab=plan&commonbuy=1&orderType=buy#/efm/subscription/token-plan/personal |
| MiniMax | MiniMax-M3 | https://platform.minimax.io/console/personal-info | https://platform.minimax.io/subscribe/token-plan |
| OpenRouter | (routing TBD) | https://openrouter.ai/keys | https://openrouter.ai/credits |

Notes:

- The Qwen console URLs are region-pinned (`ap-southeast-1`) — matches the current international token-plan endpoint. When Chinese-mainland endpoints land, add a second link pair (mainland console) alongside, per the Settings page's existing "mainland coming soon" copy.
- OpenRouter URLs were not in the bookmarks; `/keys` and `/credits` are the canonical pages — verify before shipping.
- Links open in a new tab (`target="_blank" rel="noopener"`).
- These URLs are operator-console links (they require the user's own provider account) — that is exactly right for BYOK: the customer signs up with the provider, creates a key, pastes it into Settings.

Operator quick-links (for our own dashboards, candidates for a small "Operator" section visible only to owner role): Fly.io https://fly.io/dashboard, Stripe https://dashboard.stripe.com, Clerk https://dashboard.clerk.com.

---

## Suggested implementation order

1. ~~Settings provider links (§5)~~ — done 2026-08-11: `_PROVIDER_LINKS`
   payload + card links + owner-only Operator dashboards block.
2. ~~Tier documentation in help.html + wiki (§1)~~ — done 2026-08-11:
   help.html section 19 + `docs/wiki/hosting.md`.
3. ~~`clients.db` schema additions (`tier`, vm fields, `deployment_events`)
   + migration~~ — done 2026-08-11: columns + `deployment_events` in
   `SCHEMA`, `_migrate()` PRAGMA-based ALTER for older DBs,
   `set_client_deployment()` / `record_deployment_event()` /
   `list_deployment_events()` helpers, covered by
   `tests/test_hosting_tiers.py`.
4. Sites tab tier picker at deploy (§2) — requires the slim Docker image to exist, so image work slots in here.
5. Upgrade/downgrade (§3).
6. Termination safeguards (§4) — do not ship termination without backup verification; until then, keep destroys manual via `fly` CLI.

Each step keeps the test suite green: new routes → `EXPECTED_RULES` + `scripts/wiki_tables.py`; schema changes → offline tests against tmp DBs.
