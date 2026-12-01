# Full code review — 2026-10-18 (Gilles, ZCode-era changes)

> **REMEDIATED same day:** all six P1s, the three hygiene items AND the
> full P2 batches are fixed, tested and deployed (hub 167 / coder 3803 /
> Sites 108 suites green). The review is fully closed; only the noted
> P3/cosmetic residue (e.g. token-in-URL on the lightbox new-tab, a
> possible signed-media upgrade) remains open by choice.

Scope: last 30 commits (coder), 12 commits (hub), 12 commits (Sites).
Method: three parallel deep reviews (diffs + full-file context + test
runs) + an automated secrets sweep. All suites green at review time
(coder 3792+, hub 151, Sites 101).

## Verdict

No P0s. THE ONE RULE passes in all three repos (no real secret values in
tracked files). Six P1s — each narrow but real — and a P2 batch. The
security posture is fundamentally sound; the findings below are the
fixable residue, several in code from before the recent sessions.

## P1 — fix before/early in the two-week freeze

1. **CODER — purge route accepts `..` → can rmtree the workspaces root.**
   routes_admin.py:282 validates only "/" in the uid; `..` resolves
   `_sandbox_dir` to the shared workspaces root and step 5 deletes it.
   Operator-only, but one API call from catastrophe.
   Fix: `re.fullmatch(r"user_[A-Za-z0-9]+", uid)` (or at minimum reject
   `.`/`..`/`\`) + assert `sandbox.parent == users_root` before rmtree.

2. **HUB — /api/subscription/cancel is unscoped and cancels the FIRST
   active subscription** (checkout.py:279, stripe_client.py:202): any
   product key (cloud/stores) can cancel any email's subscription, and a
   multi-product customer can have the WRONG product's paid sub
   cancelled. Every sibling money route scopes by product; cancel
   doesn't, and its test claims a gate that doesn't exist.
   Fix: add `product` to the request, same scope check as /change,
   resolve the subscription by product price map, not "first active".

3. **HUB — mid-webhook `db.commit()` can permanently swallow a Stripe
   retry** (webhooks.py:214): the trial-conversion block commits the
   event row mid-event; any later failure → 500 → Stripe retries →
   "duplicate" → entitlement grant + provisioning + email never run.
   Exactly the conversion path fixed in 8ddf38a.
   Fix: remove the inner commit; savepoint (`begin_nested`) for the
   trial marking; single outer commit.

4. **HUB — cross-product empty-slot reap tears down paid fleet slots**
   (webhooks.py:257): any stores/cloud/kucatoo-cloud
   `customer.subscription.updated` with zero slot items notifies the
   fleet orchestrator "slots=[]" for that email — and one Stripe
   customer spans products → paid slot machines get released.
   Fix: reap only when the event's subscription carries fleet items (or
   key slot state by subscription_id).

5. **SITES — data/settings.json (the credentials catalog) is untracked
   but NOT gitignored** (.gitignore lists every other data/ file): one
   `git add .`/`git add data` commits it. Currently value-free — keep it
   that way. Fix: add to .gitignore. Same hygiene in coder: add
   `images/_*` (the untracked screenshots show real credentials and must
   never be added).

6. **SITES — unescaped innerHTML in the OLDER tables** (destroys table:
   index.html 2030-2038 — `${d.name} ${d.display_name} ${d.customer}`…
   raw; usage board: `${u.user.email} ${u.reason}` raw). Customer-chosen
   values one hop upstream landing in the operator console = stored-XSS
   surface. The NEW code (Users/instances) escapes everything; retrofit
   the old blocks through esc()/escapeHtml.

## P2 — batch during the freeze window

### Coder
- Trial link-auth fails OPEN on an empty KUCATOO_TRIAL_LINK_SECRET /
  FLASK_SECRET (auth.py:214, sprite_provisioner.py:143) — forgeable
  `?kt=` for any uid under misconfig. Fail closed.
- Expiry tick discards the hub-expire status (sprite_provisioner.py:681)
  — sprite returns to pool while hub says active; rehydration can wipe a
  mid-provision sprite. Check the status; retry next tick on non-200.
- `_url_probe`/`_url_up` probe customer-settable custom_domains
  (routes_admin.py:91) — internal-reachability oracle. Reject
  private/loopback IPs in `_normalize_domain` or probe only
  *.{FLY_APP_DOMAIN}.
- Voice WS: no spend gate when the operator DashScope key serves any
  authenticated signup (voice_ws_server.py:90) + `model` query param
  concatenated raw into the upstream URL (:166, tts.py:356). Gate like
  routes_audio; `quote(model)`.
- Token-in-URL: lightbox open-in-tab puts KUCATOO_API_TOKEN in browser
  history (app.js:2232); voice WS accepts ?token= (edge logs). Consider
  short-lived signed media param; treat edge logs as secret-bearing.
- /api/instances probes 3 Fly calls + DNS + HTTPS per row per poll,
  uncached (routes_fly.py:896) — customer-triggerable load. 30s cache
  per fly_app.
- /api/auth/me leaks the buyer's full email to any wrong-account visitor
  (routes_status.py:216 + app.js:5921). Mask it.
- Dead code: `_synth_qwen` + helpers unreachable (tts.py:251); a test
  copy accidentally nested inside another test never runs
  (test_hardening.py:222); stray blank lines (routes_fly.py:838).
- files: `/api/files/read` image URL not urlencoded (routes_files.py:187);
  SVG structural check scans only 4096 bytes (long-preamble SVGs
  rejected — fail closed, minor).

### Hub
- One-free-trial-EVER has no UNIQUE(clerk_user_id) — two concurrent
  /start calls both insert (races the policy). Unique index +
  IntegrityError → 409.
- /expire and /convert stamp unconditionally; funnel counts events →
  double-stamps inflate metrics; expire-after-convert flips status
  back. Guard transitions; derive funnel from Trial.status.
- No refund handler: refunded-but-uncancelled stays entitled + counts as
  converted (the funnel miscount Gilles asked about on 2026-10-16 is
  real). Handle charge.refunded or document pair-with-cancellation.
- Trials routes accept ANY product key — scope to coder + wildcard.
- fleet_price_maps.json is TRACKED and contains LIVE price ids while its
  sibling live_price_maps.json is gitignored. Untrack + gitignore.
- Stale SlotRemoveRequest docstring still promises proration refunds
  (policy reversed f3827b4); dead product fields; remove_slot mints a
  Stripe customer on doomed removes.
- P3s: missing Optional import (stripe_client.py:59), "destroyed" status
  never set, _pool_spent_today misses cross-midnight 1d trials, inline
  getLogger, loose `in (200,400)` test asserts.

### Sites
- fmtDate() unescaped into innerHTML on unparseable values (:2103) —
  wrap call sites in esc().
- esc() doesn't sanitize URL scheme — `javascript:` hrefs would render
  (lightboxes 2278/2310/2321 + Jinja p.url). Render anchors only for
  http(s).
- CSRF inconsistency: purge/trial-reset/settings-save have it;
  destroys_sweep (destroys every overdue client app!), destroys_keep,
  team_add/remove, backup_config don't. Apply the double-submit pattern.
- users_purge interpolates uid unquoted, no `/` check (app.py:1359) —
  add both (quote with safe='').
- Failed destructive actions audit as ok:true (missing ok= kwarg) —
  purge/trial-reset/keep/sweep.
- Sprites exempt from manual-entry dedup (app.py:297) — curated sprite
  card duplicates its dynamic twin; apply host check in the sprite loop.
- _host_of ignores explicit :443/:80 ports; fleet_health caches never
  evict departed ids; dynamic remote cards render an empty quota block;
  `onsubmit="confirm('{{ p.name }}')"` breaks on apostrophes (Jinja
  escape ≠ JS-string context).

## What's notably good (keep doing)

- Coder: verified-destructive sprite wipe/quarantine; deny-by-default
  roles extended to the WS proxy; SVG serving design (CSP + endpoint-not
  -blob); purge ordering (Clerk last, retryable); masked BYOK keys.
- Hub: webhook hygiene (signature, insert-first idempotency, raw audit);
  SDK-wire-level test pins (invoice_settings, proration) that caught the
  live 502; wildcard-only operator writes; return_url allow-list.
- Sites: the new Users/instances escaping discipline; layered purge
  guards (role+CSRF+email-match+refusal) each test-pinned; centralized
  ENDPOINT_MIN_ROLE; honest fixture-based tests.

## Remediation order (proposed)

1. Now (small, surgical, before selling hardens): P1 1-6 + the two
   gitignore hygiene items + hub fleet_price_maps untrack.
2. During the freeze: the P2 batches per repo, each with tests.
3. Hosting branch (after 2026-11-01): starts from the fixed master.
