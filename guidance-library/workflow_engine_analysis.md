# Kucatoo Workflow Engine & Graph Scheduler — Performance Anti-Pattern Analysis

## Executive Summary

The workflow engine suffers from 7 min queries at /llm/query exploding to 1+ hour failures
in workflows due to compounding anti-patterns across context propagation, retry storms,
timeout misconfiguration, and synchronous blocking. The graph scheduler is well-engineered
for correctness but has several systemic performance pitfalls that multiply latency.

---

## CRITICAL ANTI-PATTERN 1: Unbounded Context Accumulation Across Graph Nodes

**File:** `app/graph_scheduler.py` lines 2842-2866 (`_get_incoming_context`)
**File:** `app/graph_scheduler.py` lines 1494-1495 (incoming context injection)

### Problem
The graph scheduler accumulates the FULL output of every predecessor node and passes it
as context to each successor. There is NO context compaction or truncation at the graph
level — the `_get_incoming_context()` function joins ALL predecessor outputs with `\n---\n`
delimiters. For a 10-node linear graph where each node produces 15K chars of output,
node 10 receives ~135K chars (135K/4 ≈ 34K tokens) of predecessor context alone.

Meanwhile, the linear workflow engine (workflow_routes.py line 2087-2098) has a context_mode
system with `compact`, `summary_only`, and `clear` modes that trigger LLM-based compaction
when approaching token limits. The graph scheduler has NONE of this.

### Evidence
- `_get_incoming_context()` (line 2842): Iterates ALL edges pointing to a node and
  concatenates predecessor outputs with no size limit
- `_execute_agent_node()` (line 1494): Injects ALL incoming context as a single system
  message: `f'Context from previous steps:\n{incoming_context}'`
- The `compact_context()` and `summarize_context()` helpers in workflow_routes.py (lines
  49-150) are only used by the linear step executor, never called from graph_scheduler.py
- The `ContextCompactor` class in `llms/context_compactor.py` exists but is only imported
  by `parallel_agent_executor.py` and the individual LLM provider files, never by the
  graph scheduler

### Impact
- Token bloat grows O(n²) for n-node graphs with fan-in
- Later nodes send requests exceeding model context windows
- Providers return errors or truncate output, triggering cascading failures
- A 7-node graph where each node produces moderate output can easily hit 50K+ tokens
  by node 5, causing timeouts as the LLM struggles to process bloated context

---

## CRITICAL ANTI-PATTERN 2: Plan-Then-Execute Multiplies LLM Calls N+1 Times

**File:** `app/graph_scheduler.py` lines 1559-1758

### Problem
Every agent node defaults to `plan_then_execute=True` (line 1559). This means each agent
node makes:
1. One LLM call to generate a plan (up to 8 items) — `_plan_node_items()` line 1077
2. One LLM call PER plan item to execute it — `_execute_plan_item()` line 1131
3. Each plan item has up to 600 seconds (10 minutes) budget

For a single agent node, this means up to 9 LLM calls (1 plan + 8 items × 5-10 min each).
For a 10-node graph, this means up to 90 LLM calls, each potentially with tool loops of
up to 15 iterations (`_ITEM_MAX_ITERATIONS = 15`, line 1018).

### Evidence
- `_PLAN_MAX_ITEMS = 8` (line 1019)
- `_ITEM_BUDGET_SECONDS = 300` (5 min per item, line 1016)
- `_ITEM_BUDGET_EXTENDED = 600` (10 min extended, line 1017)
- The plan call itself (`_plan_node_items`) adds the entire node message history as
  context (line 1092: `plan_messages = list(messages)`) plus another user message,
  further bloating context
- Plan items feed completed outputs back as assistant messages (line 1652-1655):
  `exec_messages.append({'role': 'assistant', 'content': f"[Completed item {idx+1}]: {content[:2000]}"})`
  — this accumulates token-heavy assistant messages within the node execution

### Impact
- A single graph node that would take 7 min at /llm/query takes 50-80 min in workflow
- Context grows further within plan execution as each item's output feeds back
- The plan generation call is an extra LLM roundtrip that itself can timeout on bloated
  context

---

## CRITICAL ANTI-PATTERN 3: Layered Retry Storms

**File:** `app/graph_scheduler.py` lines 1395-2278 (agent node), 3393-3559 (auto-retry),
2944-2981 (acceptance criteria retry), 1872-2143 (provider fallback + transient retry)

### Problem
There are FOUR independent retry loops stacked on top of each other:

1. **Provider transient retry** (line 1872): Each provider gets up to 2 transient retries
   with 2/4/8s backoff before falling to next provider in chain

2. **Provider fallback chain** (line 1835): Iterates through up to 5 fallback providers,
   each with its own transient retry loop

3. **Auto-retry** (`_maybe_retry_node`, line 3463): After a node fails, re-executes the
   ENTIRE node (including plan-then-execute) up to 5 times with exponential backoff,
   gated by `max_total_retries` (default 10 across entire run)

4. **Acceptance criteria retry** (lines 2944-2981 sequential, 3149-3198 concurrent):
   If a node completes but output fails acceptance criteria, re-executes the ENTIRE node
   again up to max_retries times

Each retry re-runs the full `_execute_node` -> `_execute_agent_node` path, which includes
the plan-then-execute loop with its own N LLM calls.

### Evidence
- `transient_retry_max = 2` (line 1814)
- Provider fallback chain depth up to 5 (line 1798: `get_fallback_chain(provider, max_depth=5)`)
- `_MAX_RETRIES_PER_NODE_CEILING = 5` (line 3388)
- `max_total_retries` default 10 (line 3491)
- Acceptance criteria retry while loop (lines 3149-3181) calls
  `_execute_node_with_app_context()` which re-runs the entire node
- Backoff can be up to 30s per retry (line 3425)

### Impact
- Worst case: a single node can execute 5 (fallback) × 3 (transient) × 5 (auto-retry)
  × 5 (criteria retry) = 375 LLM call attempts (each potentially multi-item)
- With plan-then-execute, this balloons to thousands of LLM calls
- Each retry burns time and tokens; the `global_retry_count` cap (default 10) is shared
  across ALL nodes, so early nodes consuming retries starve later nodes
- time.sleep() calls in retry loops block the main scheduler thread for sequential nodes

---

## HIGH ANTI-PATTERN 4: 3600s (1-hour) Default Node Timeout

**File:** `app/graph_scheduler.py` line 3095

### Problem
```python
node_timeout = execution_config.get('node_timeout_seconds', 3600)
```

The default per-node timeout is 1 HOUR. This means the scheduler will wait up to 1 hour
for a single node before marking it as timed out. For concurrent nodes, ALL nodes in the
batch must complete before the `as_completed` loop exits — one slow node blocks successor
activation for the entire batch.

### Evidence
- The `as_completed` call (line 3278) uses this 3600s timeout for the entire batch
- When TimeoutError fires (line 3303), `future.cancel()` is only best-effort and "background
  thread may keep running" (line 3308 comment)
- The SSE keepalive timeout is 660s (11 min, line 5923: `event_queue.get(timeout=660)`)
  which is misaligned with the 3600s node timeout

### Impact
- A hung LLM call or network issue causes the workflow to appear frozen for up to an hour
- The SSE connection may timeout (proxy/browser timeout typically 60-300s) before the
  node timeout fires, causing client disconnect
- Client disconnect triggers the finalize path (line 5975: `graph_thread.join(timeout=5)`)
  which only waits 5 seconds — the worker thread keeps running in the background

---

## HIGH ANTI-PATTERN 5: Synchronous Blocking in the Main Scheduler Loop

**File:** `app/graph_scheduler.py` lines 2869-2992 (sequential), 3052-3344 (concurrent)

### Problem
The main `execute_graph` loop processes nodes in batches. For sequential nodes (switch,
loop, interaction), it blocks synchronously with `time.sleep()` during retries and
acceptance criteria re-execution. Even for concurrent agent nodes, the `_process_concurrent_result`
closure (line 3103) performs acceptance criteria retries SYNCHRONOUSLY within the
`as_completed` loop — blocking the collection of other concurrent results.

### Evidence
- Sequential acceptance criteria retry loop (lines 2944-2964) calls `time.sleep(wait)`
  and `_execute_node()` inline
- Concurrent acceptance criteria retry (lines 3175-3178) calls
  `_execute_node_with_app_context()` inline inside the `_process_concurrent_result`
  closure, which is called inside the `for future in _as_completed()` loop
- This means if node A is being criteria-retried, node B's completed future sits
  uncollected until A finishes retrying

### Impact
- Concurrent nodes don't actually progress independently — one node's retry blocks
  processing of other completed nodes
- Sequential time.sleep() backoffs waste wall-clock time even when no retry is needed

---

## HIGH ANTI-PATTERN 6: O(n²) Edge Scan for Incoming Context

**File:** `app/graph_scheduler.py` lines 2842-2866

### Problem
`_get_incoming_context()` scans ALL edges in the graph for every node to find predecessors:
```python
for src_key, edges in state.edge_map.items():
    for edge in edges:
        if edge['target_key'] == node_key:
```

This is O(E) per node, making total context resolution O(N×E) for the graph. For a dense
graph with 20 nodes and 40 edges, that's 800 iterations per scheduling cycle. The function
is also called once per node per retry (acceptance criteria retries re-read context).

### Evidence
- No reverse-index (predecessor map) is built during `_build_graph()`
- The `edge_map` is keyed by source, not target, requiring full scan for predecessors
- This function is called for every ready node AND every restart queue entry (line 3330)

---

## MEDIUM ANTI-PATTERN 7: os.environ Process-Level State for Node Attribution

**File:** `app/graph_scheduler.py` lines 3633-3650, 3727-3744

### Problem
Node attribution uses `os.environ` (`KUCATOO_CURRENT_NODE_KEY`, `KUCATOO_CURRENT_RUN_ID`,
`KUCATOO_CURRENT_NODE_ROLE`) which is process-level state shared across ALL threads.

While the code saves/restores previous values in a finally block (lines 3727-3744), this
is NOT thread-safe. Two concurrent agent nodes running in the ThreadPoolExecutor can
clobber each other's env vars:

1. Thread A sets `KUCATOO_CURRENT_NODE_KEY = "node_A"`
2. Thread B sets `KUCATOO_CURRENT_NODE_KEY = "node_B"`
3. Thread A's tool call sees "node_B" instead of "node_A"

### Evidence
- `os.environ` is process-global, not thread-local
- Concurrent agent nodes execute in ThreadPoolExecutor workers (line 3081-3086)
- The save/restore pattern (lines 3633-3650) is correct for sequential execution but
  racy for concurrent execution
- Comment at line 3631 acknowledges this: "per-node execution serializes within a run
  (graph_scheduler hands off node-by-node)" — but concurrent agents run simultaneously

---

## MEDIUM ANTI-PATTERN 8: No Context Compaction Between Plan Items

**File:** `app/graph_scheduler.py` lines 1594-1712

### Problem
Within plan-then-execute, each completed item's output is appended to `exec_messages`
as an assistant message (line 1652-1655), truncated to 2000 chars. But the BASE messages
already contain all the system prompts, persona prompts, incoming context, and the node
prompt. As items execute, the message list grows without bound.

The `compact_context_if_needed` import in `parallel_agent_executor.py` (line 13) shows
the compactor exists, but `_execute_plan_item` and `_execute_agent_node` never invoke it.

### Evidence
- `exec_messages = list(messages)` (line 1599) — copies full bloated context
- Each item appends assistant message (line 1653-1655): up to 2000 chars per item
- For 8 items, that's up to 16K additional chars added to already-bloated context
- No call to `compact_context` or `compact_messages` anywhere in `_execute_agent_node`

---

## MEDIUM ANTI-PATTERN 9: Daemon Thread + join(timeout=5) Loses In-Flight Results

**File:** `app/workflow_routes.py` lines 5910-5915, 5975

### Problem
The graph execution runs in a daemon thread (`_BgWorker`, daemon=True at line 911).
When the SSE generator's `finally` block runs (line 5975), it only joins for 5 seconds:
```python
graph_thread.join(timeout=5)
```

If the graph is still running (which is the normal case for multi-minute workflows),
the join times out and the main response returns. The daemon thread continues but:
1. Its results may never be collected if the process exits
2. The `_finalize_graph_run` call in the `finally` block may see `graph_result_holder[0]`
   as `None` and mark the run as CANCELLED (line 243-250)
3. Meanwhile the worker thread's finally block also calls `_finalize_graph_run` — creating
   a race condition on who finalizes first

### Evidence
- Daemon threads are killed when the main thread exits (Python docs)
- The idempotency guard in `_finalize_graph_run` (line 223-231) mitigates this but the
  first caller to reach finalize wins — if the SSE wrapper finalizes with `result=None`,
  the run is marked CANCELLED even though the worker thread is still running

---

## MEDIUM ANTI-PATTERN 10: Cancel Event Cleared for Budget Abort Leaks into Operator Cancel

**File:** `app/graph_scheduler.py` lines 1964-1969

### Problem
When a cascade budget abort fires, the code clears the shared `cancel_event`:
```python
if cancel_event is not None and cancel_event.is_set():
    cancel_event.clear()
```

This `cancel_event` is the SAME event used for operator-initiated cancellation. If an
operator cancels the node during a budget abort window, the `clear()` undoes the cancel.
The node then continues executing on the next provider in the fallback chain despite
the operator's explicit cancellation request.

---

## LOW ANTI-PATTERN 11: SQLite Under Concurrent ThreadPoolExecutor Workers

Multiple ThreadPoolExecutor workers (up to 4 concurrent agent nodes) all perform DB
writes via SQLAlchemy. SQLite's write concurrency is limited to one writer at a time.
Under concurrent execution, workers will serialize on `db.session.commit()` calls, and
the `db.session` is shared (Flask-SQLAlchemy uses scoped sessions per thread but the
underlying SQLite file handle is the same).

The `_persist_run_to_db` function (called after every node completion) and the
`_run_heartbeat` ticker both perform commits, creating contention.

---

## Summary of Root Causes for "7 min → 1+ hour" Degradation

| Factor | Linear (/llm/query) | Graph Workflow | Multiplier |
|--------|---------------------|----------------|------------|
| LLM calls per step | 1 | 1 (plan) + up to 8 (items) = 9 | 9× |
| Provider fallback | 0-1 | Up to 5 providers × 3 transient = 15 | 15× |
| Auto-retry | 0 | Up to 5 × full re-execution | 5× |
| Criteria retry | 0 | Up to 5 × full re-execution | 5× |
| Context size | Single prompt | Cumulative all predecessors | 2-10× |
| Timeout budget | Provider timeout (~5 min) | 3600s per node × retries | Variable |
| **Worst case** | **7 min** | **7 min × 9 × 15 × 5 × 5 = ~110 hours** | |

In practice, the global_retry_count cap (default 10) and provider dead-registry limit
the worst case. But realistic failures still multiply:
- 9 plan-items × 2 providers × 2 transient retries × 2 auto-retries = 72 LLM calls
- Each call with bloated context takes longer, increasing timeout risk
- Timeout triggers more retries, creating a positive feedback loop

---

## Recommended Fixes (Priority Order)

1. **Add context compaction to graph scheduler** — Call `compact_context()` or apply
   message contracts with `truncate_to_tokens()` on incoming context before injection
2. **Disable plan-then-execute by default** or limit to 2-3 items — The 9× call
   multiplier is the single largest performance killer
3. **Reduce default node_timeout_seconds to 600** (10 min) — Align with SSE keepalive
4. **Move acceptance criteria retries to background** — Don't block the as_completed loop
5. **Build a reverse edge index** in `_build_graph()` for O(1) predecessor lookup
6. **Use thread-local storage** instead of os.environ for node attribution
7. **Cap total LLM calls per node** — Add a hard limit (e.g., 20 calls per node)
   regardless of retry/plan layers
8. **Non-blocking retry queue** — Submit retries to the executor instead of running inline
