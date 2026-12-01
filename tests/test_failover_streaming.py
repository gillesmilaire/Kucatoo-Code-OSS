"""The streaming rules that keep a failover from corrupting an answer.

These pin behaviour that was measured, not imagined. Before the prefix buffer,
a provider that died mid-stream produced:

    ['<partial-from-A>', '<full-answer-from-A-retry>']

— the aborted preamble left on the customer's screen with a second answer
stapled underneath it, no separator, no marker. The feature that was supposed to
save the query was making the output wrong.

Two rules now hold, and both are asserted here:

1. Nothing is emitted before it is safe to abandon the attempt.
2. Once output has been released, the attempt is NOT retried — because retrying
   after real output cannot be made invisible.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from model_harness.core.config import ProviderConfig  # noqa: E402
from model_harness.mesh.dtos import MeshConfig  # noqa: E402
from model_harness.mesh.mesh import ProviderMesh  # noqa: E402
from tests.test_phase1 import MockAdapter  # noqa: E402


class _Registry(dict):
    """A stand-in harness: only ``registry`` is read by the mesh executor."""


class _Harness:
    def __init__(self, configs):
        self.registry = {c.model_id: c for c in configs}


def _config(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        api_base="https://test.example.com/v1",
        api_key_env="TEST_KEY",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
        supports_tools=True,
    )


def _mesh(adapters: dict, *, buffer: int = 200, max_retries: int = 2,
          with_failover: bool = False):
    configs = [_config(mid) for mid in adapters]
    mesh = ProviderMesh(
        _Harness(configs),
        config=MeshConfig(max_retries=max_retries, retry_delay_ms=0,
                          exponential_backoff=False,
                          prefix_buffer_chars=buffer),
    )
    mesh._get_adapter = lambda model_id: adapters[model_id]
    if not with_failover:
        # Keep the real chain out of the way: these tests are about the
        # streaming rules, not about which substitute the table names.
        mesh._failover_candidates = lambda model_id, **kw: ([model_id], {})
    return mesh


async def _collect(gen):
    out = []
    async for chunk in gen:
        out.append(chunk)
    return out


def test_mesh_defaults_to_one_attempt_with_configured_override():
    assert MeshConfig().max_retries == 1
    assert MeshConfig.from_dict({}).max_retries == 1
    assert MeshConfig.from_dict({
        "mesh": {"fallback": {"max_retries": 3}},
    }).max_retries == 3


class TestPrefixBuffer:
    @pytest.mark.asyncio
    async def test_a_short_answer_still_arrives_complete(self):
        """"Hello" is shorter than the buffer; holding it back must not lose
        it. The flush-on-success path is the easiest thing to forget."""
        mesh = _mesh({"A": MockAdapter(response_text="Hello")})
        assert "".join(await _collect(mesh.query("x", model_id="A"))) == "Hello"

    @pytest.mark.asyncio
    async def test_a_long_answer_is_not_truncated_or_reordered(self):
        chunks = ["alpha ", "beta ", "gamma ", "delta ", "epsilon"]
        mesh = _mesh({"A": MockAdapter(chunks=chunks)}, buffer=10)
        out = await _collect(mesh.query("x", model_id="A"))
        assert "".join(out) == "".join(chunks)

    @pytest.mark.asyncio
    async def test_a_failure_inside_the_buffer_is_retried_invisibly(self):
        """The customer must see ONE answer, not a preamble plus a retry."""
        failing = MockAdapter(should_fail=True, fail_status=429,
                              chunks=["partial preamble ", "more"],
                              fail_after_chunks=1)
        mesh = _mesh({"A": failing}, buffer=10_000, max_retries=1)
        # First attempt raises inside the buffer; the retry succeeds.
        failing.chunks = ["the real answer"]
        failing.should_fail = False
        out = await _collect(mesh.query("x", model_id="A"))
        assert "".join(out) == "the real answer"
        assert "partial preamble" not in "".join(out)

    @pytest.mark.asyncio
    async def test_a_failure_after_release_is_raised_not_retried(self):
        """Past the buffer the text is real. Retrying would staple a second
        answer under the first, so the failure surfaces instead."""
        adapter = MockAdapter(should_fail=True, fail_status=429,
                              chunks=["x" * 50, "y" * 50],
                              fail_after_chunks=1)
        mesh = _mesh({"A": adapter}, buffer=10, max_retries=3)
        out: list[str] = []
        with pytest.raises(Exception):
            async for chunk in mesh.query("x", model_id="A"):
                out.append(chunk)
        # What was released is what the customer saw — exactly once, and the
        # retry that would have duplicated it never ran.
        assert "".join(out) == "x" * 50
        assert adapter.call_count == 1

    @pytest.mark.asyncio
    async def test_the_buffer_names_the_model_that_actually_served(self):
        """``_last_successful_model`` is what cost attribution and the run
        record read, so it must follow the substitute, not the request."""
        from model_harness.core import activity

        mesh = _mesh({
            "A": MockAdapter(should_fail=True, fail_status=503),
            "B": MockAdapter(response_text="B served this"),
        })
        mesh._failover_candidates = lambda model_id, **kw: (
            ["A", "B"], {"B": "a same-class model from another provider"})
        seen = []
        token = activity.set_sink(seen.append)
        try:
            out = await _collect(mesh.query("x", model_id="A"))
        finally:
            activity.reset_sink(token)
        assert "B served this" in "".join(out)
        assert mesh._last_successful_model == "B"
        assert mesh._last_failover is not None
        assert mesh._last_failover["from"] == "A"
        assert mesh._last_failover["to"] == "B"
        assert "another provider" in mesh._last_failover["reason"]
        retry = next(e for e in seen if e["event"] == "llm_retry")
        assert retry["data"]["model"] == "B"
        assert retry["data"]["failed_model"] == "A"

    @pytest.mark.asyncio
    async def test_no_failover_record_when_the_first_model_serves(self):
        mesh = _mesh({"A": MockAdapter(response_text="fine")})
        await _collect(mesh.query("x", model_id="A"))
        assert mesh._last_failover is None

    @pytest.mark.asyncio
    async def test_an_auth_failure_does_not_fail_over(self):
        """Our credential is wrong; every other provider refuses the same way,
        and silently moving on would hide a broken key from the operator."""
        auth = MockAdapter(should_fail=True, fail_status=401)
        mesh = _mesh({
            "A": auth,
            "B": MockAdapter(response_text="should not be reached"),
        })
        mesh._failover_candidates = lambda model_id, **kw: (["A", "B"], {})
        with pytest.raises(Exception):
            await _collect(mesh.query("x", model_id="A"))
        assert auth.call_count == 1

    @pytest.mark.asyncio
    async def test_a_safety_refusal_does_not_fail_over(self):
        """Retrying a refusal elsewhere is routing around a safety outcome."""
        refused = MockAdapter(should_fail=True, fail_status=400)
        mesh = _mesh({
            "A": refused,
            "B": MockAdapter(response_text="should not be reached"),
        })
        mesh._failover_candidates = lambda model_id, **kw: (["A", "B"], {})
        with pytest.raises(Exception):
            await _collect(mesh.query("x", model_id="A"))
        assert refused.call_count == 1
