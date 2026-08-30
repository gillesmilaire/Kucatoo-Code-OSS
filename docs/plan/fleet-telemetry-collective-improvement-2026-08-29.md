# Fleet Telemetry & Collective Improvement — Phase 1 (Opt-in Fleet Diagnostics)

Date: 2026-08-29
Status: proposal — for review, not started
Related: `docs/plan/model-profile-optimization-loop-2026-08-11.md`, `docs/plan/hosting-shared-fleet-evaluation-alibaba-akamai-2026-08-18.md`, `docs/plan/loop-autopilot-plan-2026-08-13.md`

## Summary

Today every customer VM runs its own copy of the harness and its own
profile-optimization loop, so learnings are siloed per instance — a customer
whose traffic trains a better profile gets the benefit alone, and the fleet
never compounds. This document proposes the **first slice** of a collective
improvement loop: an **opt-in** fleet-telemetry channel that sends only
**aggregate, per-model diagnostics** (no prompts, no responses, no code, no
files) from customer instances to the control plane, giving the operator a
cross-instance "how is the fleet performing" view.

It is deliberately the smallest, safest slice. It does **not** yet distribute
improvements back to instances, and it does **not** aggregate profile-proposal
bundles (which can cite prompt excerpts as evidence) — both are later phases
gated on this one and on a separate evidence-redaction design.

The build is off the critical path: it is flag-gated (default OFF), fail-open,
and touches no part of the live query path, so it can proceed in parallel with
product roll-out without endangering kucatoo-code reliability.

## Motivation

Three levels of "improvement" exist and only the first two are wired today:

1. **Prompt-level** — a customer rewrites their own prompt. Occasionally
   useful, but the customer cannot change the harness, so an analytics report
   that says "the harness under-performed" gives them no lever to act on.
2. **Instance-level** — `profile-optimize` (Stage B of the model-profile loop)
   diagnoses and proposes a per-model profile change, but the human applies it
   **on that instance only**.
3. **Collective** — the missing level: learnings from many instances combine
   into one shared harness improvement that benefits everyone.

The profile-optimize loop is already built with a human-in-the-middle gate
(diagnose → propose → evaluate → operator reviews → adopts). Phase 1 here
builds only the *fleet visibility* that makes that gate able to see across
instances. Distribution (the "apply fleet-wide" half) is Phase 2.

## Scope

**In scope (Phase 1)**

- An opt-in, per-instance toggle (default **OFF**).
- A small instance-side collector that reads the *already-existing* per-model
  diagnostics (the deterministic output of `evals.diagnosis.diagnose()`) plus
  aggregate usage counters, and redacts it down to a fixed, aggregate-only
  schema.
- A periodic, fail-open push to the control plane.
- A control-plane receive endpoint (operator-auth'd) that stores payloads.
- A minimal operator "fleet" view on the Jobs page: instance list + per-model
  aggregate table (latency/error/cost/success), no per-query drill-down.

**Out of scope (later phases)**

- Distributing profile changes back to instances (Stage C adoption fleet-wide).
- Aggregating profile-proposal bundles (they may cite prompt excerpts as trace
  evidence — needs its own redaction design).
- Cross-instance *raw* query or history data of any kind.
- Auto-adoption — every shared improvement stays human-gated.

## Privacy contract (customer-facing)

This is the load-bearing part. The promise to customers must be concrete and
verifiable, and the implementation must make violations structurally hard, not
just "we promise."

**Customer-facing assurance (draft copy for the Settings toggle):**

> **Help improve Kucatoo (optional).**
> Share anonymous, aggregate usage signals with Kucatoo so the harness can be
> improved fleet-wide. Only per-model aggregates are sent — **never your
> prompts, responses, code, files, or conversation history.** Each model's
> query count, success/error rate, latency, token totals, and cost totals are
> combined into a summary; individual requests are not transmitted and cannot
> be reconstructed. This is off by default, and you can turn it off at any
> time; turning it off stops future sends immediately.

**Engineering guarantees**

1. **Allow-list schema.** The payload is a fixed JSON schema of aggregate
   numbers (counts, rates, percentiles, totals). The collector serializes
   through a dataclass whose fields are all `int`/`float`/`str` scalars; any
   non-conforming field is dropped, not sent.
2. **No free text.** No `prompt`, `response`, `messages`, `history`, `path`,
   `filename`, or `content` fields exist in the schema. The only free-text
   field is the instance slug (needed to attribute the payload).
3. **Redaction review step.** The collector has a unit test that throws if the
   schema ever gains a string field not on an explicit allow-list.
4. **Opt-in default OFF.** A non-opted instance sends nothing and behaves
   exactly as today.

## Architecture

```
customer VM (kucatoo-code, opt-in)                 control plane (coder.kucatoo.ai)
────────────────────────────────────               ────────────────────────────────
existing: usage stats + evals.diagnosis            POST /api/fleet/telemetry (API_TOKEN)
   │                                                         │
   ▼                                                         ▼
fleet_collector.py (aggregate + redact)             fleet_store (SQLite: fleet_telemetry table)
   │                                                         │
   ▼                                                         ▼
periodic push (scheduler hook, fail-open)          Jobs page "Fleet" panel (operator only)
```

- **Instance side**: a new `model_harness/fleet/collector.py` builds the
  payload; `model_harness/fleet/push.py` POSTs it. The push is scheduled via the
  existing `workflow_scheduler` (a disabled-by-default interval schedule), so no
  new daemon is added.
- **Control-plane side**: a new route in `routes_fleet.py` (operator-gated like
  the scheduler blueprint) + a `fleet_telemetry` table in `clients.db`.
- **No query-path changes.** The collector reads existing artifacts
  (`<DATA_DIR>/diagnosis/*.json`, usage stats) — it is never invoked during a
  query.

## Payload schema (what is shared)

```json
{
  "schema_version": 1,
  "instance": "client-000032006-lhtaok",
  "window_start": "2026-08-28T00:00:00Z",
  "window_end": "2026-08-29T00:00:00Z",
  "models": {
    "deepseek-v4-flash": {
      "queries": 412,
      "success_rate": 0.972,
      "error_rate": 0.028,
      "latency_ms": { "p50": 1180, "p95": 3410, "p99": 6100 },
      "prompt_tokens": 812000,
      "completion_tokens": 391000,
      "cache_hit_tokens": 204000,
      "cost_usd": 2.41,
      "error_types": { "quota": 3, "timeout": 2, "rate_limit": 1, "other": 6 }
    }
  }
}
```

Everything is aggregate. `error_types` is a small closed set of counts. No
timestamps below the window granularity (day), no per-query rows, no text.

## Opt-in mechanism

- Env flag `FLEET_TELEMETRY_OPT_IN` (default unset → OFF).
- A Settings-page toggle (customer-facing) that writes the flag; the copy above
  is shown next to it.
- The operator can also enable it fleet-wide later, but the default remains OFF
  for every new instance.

## Effort estimate

Solo developer, focused, low-uncertainty work (all data sources already exist):

| Component | Effort |
|---|---|
| `fleet/collector.py` (aggregate + redact) + schema dataclass | 1–2 days |
| `fleet/push.py` (fail-open, scheduler hook, opt-in flag) | 0.5–1 day |
| Settings toggle + customer copy | 0.5 day |
| Control-plane `routes_fleet.py` + `fleet_telemetry` table | 1 day |
| Operator "Fleet" panel on Jobs page | 1–2 days |
| Redaction/leak tests + safety review | 1 day |
| **Total** | **≈ 5–7 days** |

Slicing: the smallest shippable unit (collector + push + endpoint + a raw table
on Jobs, no charts) is **~3 days**; the chart/panel polish is the remainder.

## Risk register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Privacy breach (prompt/response leaks in payload) | Low | High | Allow-list schema, scalar-only dataclass, leak-detection test, no free-text fields |
| kucatoo-code reliability regression | Low | High | Flag-gated OFF, fail-open on every network/serialize step, no query-path changes, separate deploy |
| Roll-out delay | Medium | Medium | v1 is off the critical path and parallelizable; smallest shippable unit first |
| Endpoint abuse / spoofed telemetry | Low | Medium | Operator API_TOKEN auth; instance slug validated; rate-limited |
| Cost of the channel | Low | Low | Tiny periodic JSON (a few KB/day/instance) |
| Empty/unhelpful fleet view (no instances opt in) | Medium | Low | Opt-in copy + operator enablement; the loop still works with a handful of instances |

## Roll-out safety (keeping kucatoo-code reliable)

1. **Default OFF.** A build with the feature merged changes nothing unless the
   flag is set — so it can ship with other roll-out work safely.
2. **Fail-open everywhere.** Every collector/serialize/push step is wrapped;
   a telemetry failure is logged and returns, never raised, never affects a
   query.
3. **No hot-path changes.** The collector runs on the scheduler, not during
   request handling; the query path is untouched.
4. **Separate deploy + feature flag.** Rolled out behind the env flag first on
   the control plane, then enabled on one test instance before any opt-in
   customer.
5. **Backward/forward compatible schema.** `schema_version` allows future
   additions without breaking existing receivers.

## Phased milestones

- **M0 (this doc)** — approve scope, privacy contract, and effort.
- **M1 (~3 days)** — collector + redaction + push + control-plane endpoint +
  raw fleet table on Jobs (no charts), all behind the flag.
- **M2 (~2 days)** — Settings toggle + copy + the fleet panel with per-model
  aggregate table.
- **M3 (later, separate proposal)** — proposal-bundle aggregation with
  evidence redaction, then fleet-wide adoption (human-gated) — the actual
  collective improvement loop.

## Decisions for review

1. **Privacy contract** — approve the "aggregate-only, no free text" line and
   the draft customer copy.
2. **Opt-in default** — confirm OFF by default for every new instance.
3. **Where the fleet view lives** — Jobs page panel (proposed) vs. a dedicated
   `/fleet` page.
4. **Attribution id** — use the instance slug (`client-…`) as the payload id
   (proposed), vs. a separate anonymous id.
5. **Proceed gate** — build M1 only, and revisit M2/M3 after M1 is proven on
   the control plane and one test instance.
