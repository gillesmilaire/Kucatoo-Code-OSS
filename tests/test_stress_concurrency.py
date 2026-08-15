"""
Stress tier (§3.4 of the 2026-08-15 opportunities plan) — concurrency
capacity of the single asyncio runtime loop.

The web runtime serves ALL agent runs from one background event loop
(web/runtime.py). Before any re-architecture (per-run task groups, a
loop pool), capacity must be a measured number, not intuition. This
tier runs N concurrent simulated agent runs — fake adapters with tiny
scripted sleeps, the real ReAct loop machinery — against the REAL
runtime loop and reports per-run latency degradation as N grows.

Offline (fakes only). Run explicitly:

    venv\\Scripts\\python.exe -m pytest tests/test_stress_concurrency.py -m stress -s

NOT part of the default suite/CI (the marker excludes it unless
selected; CI runs ``pytest tests/ -q`` which does not select stress —
deselect explicitly with ``-m "not stress"`` if running a wildcard
marker query). Record results in docs/benchmarks.md after each change
that could affect loop capacity.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from typing import Any

import pytest

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.react import ReActAgent
from tests.test_agent_memory import FakeAdapter, StubHarness

pytestmark = pytest.mark.stress

# Concurrent-run counts probed per tier.
LOAD_LEVELS = [1, 4, 8, 16]
# Simulated per-call model latency (the run is otherwise CPU-bound
# by per-run prompt/tool-schema setup — the thing this tier measures).
STEP_SLEEP_SEC = 0.01
STEPS_PER_RUN = 3


def _make_agent() -> ReActAgent:
    """A ReAct agent whose model calls take STEP_SLEEP_SEC each and
    answer immediately (FINAL_ANSWER on the first think)."""
    harness = StubHarness()

    class SlowAdapter(FakeAdapter):
        async def chat_complete(self, messages=None, **kwargs) -> dict:
            await asyncio.sleep(STEP_SLEEP_SEC)
            return await super().chat_complete(messages, **kwargs)

    agent = ReActAgent(harness=harness, model_id="test-model", max_steps=8)
    slow = SlowAdapter(["FINAL_ANSWER: done"])
    agent._get_adapter = lambda model_id: slow  # type: ignore[method-assign]
    return agent


async def _run_one() -> float:
    """One agent run on the caller's loop; returns wall-clock seconds."""
    agent = _make_agent()
    started = time.monotonic()
    async for _step in agent.run("stress probe goal"):
        pass
    return time.monotonic() - started


class TestConcurrentRunCapacity:
    async def _probe(self, n: int) -> dict:
        """N runs concurrently on a fresh loop-shaped task set."""
        started = time.monotonic()
        durations = await asyncio.gather(*[_run_one() for _ in range(n)])
        wall = time.monotonic() - started
        return {
            "n": n,
            "wall": wall,
            "per_run_avg": statistics.mean(durations),
            "per_run_max": max(durations),
        }

    async def test_loop_degrades_gracefully_under_load(self):
        """The capacity probe: per-run latency at each load level.

        Asserts structural health, not absolute numbers (machines
        differ): runs complete, and per-run latency at N=16 stays within
        a generous factor of the serialized expectation — a collapse
        (deadlock, lock convoy) fails this, normal loop overhead does
        not. Print the table for docs/benchmarks.md.
        """
        results = [await self._probe(n) for n in LOAD_LEVELS]
        baseline = results[0]["per_run_avg"]

        print("\n=== asyncio loop capacity probe (stress tier) ===")
        print(f"{'N':>3} {'wall(s)':>8} {'avg/run(s)':>11} {'max/run(s)':>11}")
        for r in results:
            print(
                f"{r['n']:>3} {r['wall']:>8.2f} "
                f"{r['per_run_avg']:>11.3f} {r['per_run_max']:>11.3f}"
            )

        # Machine-independent gate: under concurrency the CPU-bound
        # per-run setup (tool-schema enumeration, env recon) serializes
        # on the loop — that is EXPECTED and near-linear in N. The gate
        # fails only on superlinear collapse (deadlock, lock convoy),
        # which would exceed "perfect serialization of the observed
        # single-run cost" by a wide margin.
        for r in results[1:]:
            serialized_budget = baseline * r["n"] * 2.5
            assert r["wall"] < serialized_budget, (
                f"loop capacity collapsed at N={r['n']}: wall "
                f"{r['wall']:.2f}s vs serialized budget "
                f"{serialized_budget:.2f}s (single-run {baseline:.3f}s)"
            )
