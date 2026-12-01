"""Tests for cross-provider failover: the substitute chain and failure policy.

Two pure modules, so these run without a provider, a network or a Flask context:

* ``mesh/substitutes.py`` — what may stand in for a model, in what order.
* ``mesh/failures.py`` — which failures justify trying.

The assertions that matter most are the negative ones. A failover that fires on
a broken credential hides an operator problem; one that fires on a safety
refusal routes around a safety outcome; one that fires on a bad request burns
the customer's budget on a retry that cannot succeed. Those are the tests worth
reading.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from model_harness.mesh import failures, substitutes  # noqa: E402


class _Cfg:
    """A stand-in ProviderConfig — only the fields the chain reads."""

    def __init__(self, model_id, *, provider="kimi", cin=0.001, cout=0.002,
                 tools=True, vision=False):
        self.model_id = model_id
        self.provider = provider
        self.cost_per_1k_input = cin
        self.cost_per_1k_output = cout
        self.supports_tools = tools
        self.supports_vision = vision


def _registry(*cfgs):
    return {c.model_id: c for c in cfgs}


#: A registry shaped like the real one for the models these tests use.
def _realistic_registry():
    return _registry(
        _Cfg("k3", provider="kimi", cin=0.003, cout=0.015),
        _Cfg("glm-5.3", provider="glm", cin=0.003, cout=0.008),
        _Cfg("qwen3.8-max", provider="qwen", cin=0.003, cout=0.008),
        _Cfg("moonshotai/kimi-k3", provider="openrouter",
             cin=0.0023, cout=0.01155),
        _Cfg("z-ai/glm-5.3", provider="openrouter", cin=0.0014, cout=0.0044),
        _Cfg("deepseek-flash", provider="deepseek", cin=0.0003, cout=0.0012),
        _Cfg("z-ai/glm-5.3-flash", provider="openrouter",
             cin=0.00007, cout=0.00025),
    )


class TestChainResolution:
    def test_it_resolves_the_table_not_the_name(self):
        """k3 → moonshotai/kimi-k3 (the table), never a name guess."""
        ctx = substitutes.FailoverContext(enabled=True, openrouter_funded=True)
        chain = substitutes.chain_for("k3", registry=_realistic_registry(),
                                      ctx=ctx)
        assert chain, "the committed table maps k3"
        assert chain[0].model_id == "moonshotai/kimi-k3"
        assert chain[0].kind == substitutes.KIND_SAME_MODEL_OPENROUTER

    def test_openrouter_first_only_when_the_key_is_funded(self):
        """D1/D2a: a BYOK key that cannot pay must not be tried first — a
        keyless or unfunded customer gets the cross-vendor chain instead."""
        registry = _realistic_registry()
        funded = substitutes.chain_for(
            "k3", registry=registry,
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=True))
        unfunded = substitutes.chain_for(
            "k3", registry=registry,
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=False))
        assert funded[0].kind == substitutes.KIND_SAME_MODEL_OPENROUTER
        assert all(s.kind != substitutes.KIND_SAME_MODEL_OPENROUTER
                   for s in unfunded)
        assert unfunded, "the cross-vendor half still applies"

    def test_a_disabled_context_yields_nothing(self):
        assert substitutes.chain_for(
            "k3", registry=_realistic_registry(),
            ctx=substitutes.FailoverContext(enabled=False)) == []

    def test_an_unmapped_model_yields_nothing(self):
        """No table entry means no failover — never an inferred one."""
        assert substitutes.chain_for(
            "some-new-model", registry=_realistic_registry(),
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=True)) == []

    def test_a_candidate_absent_from_the_registry_is_skipped(self):
        """An OpenRouter id the harness never registered cannot be called."""
        registry = _registry(_Cfg("k3", provider="kimi", cin=0.003,
                                  cout=0.015))
        chain = substitutes.chain_for(
            "k3", registry=registry,
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=True))
        assert all(s.model_id in registry for s in chain)

    def test_tool_parity_is_required_for_an_agent_run(self):
        registry = _realistic_registry()
        registry["moonshotai/kimi-k3"] = _Cfg(
            "moonshotai/kimi-k3", provider="openrouter", tools=False,
            cin=0.0023, cout=0.01155)
        chain = substitutes.chain_for(
            "k3", registry=registry,
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=True,
                                            requires_tools=True))
        assert all(s.model_id != "moonshotai/kimi-k3" for s in chain)

    def test_a_much_pricier_substitute_is_refused(self):
        """A failover must not turn a cheap query into an expensive one."""
        registry = _registry(
            _Cfg("cheap", provider="deepseek", cin=0.0001, cout=0.0001),
            _Cfg("moonshotai/kimi-k3", provider="openrouter",
                 cin=0.05, cout=0.15),
        )
        real_table = substitutes.table
        substitutes.table = lambda: {"models": {"cheap": {
            "openrouter": {"id": "moonshotai/kimi-k3", "probed_agentic": True},
            "siblings": [],
        }}}
        try:
            chain = substitutes.chain_for(
                "cheap", registry=registry,
                ctx=substitutes.FailoverContext(enabled=True,
                                                openrouter_funded=True,
                                                max_cost_multiplier=1.5))
        finally:
            substitutes.table = real_table
        assert chain == []

    def test_the_chain_is_capped(self):
        ctx = substitutes.FailoverContext(enabled=True, openrouter_funded=True,
                                          chain_limit=1)
        chain = substitutes.chain_for("k3", registry=_realistic_registry(),
                                      ctx=ctx)
        assert len(chain) == 1

    def test_a_cheaper_substitute_is_never_refused(self):
        """The case that silently disabled the cross-vendor half.

        Our declared rates for the cheapest models straddle a band edge:
        ``deepseek-flash`` blends to $0.57 (band 2) while ``glm-5.3-flash``
        blends to $0.26 (band 1). Exact band equality therefore refused the
        cheaper budget substitute sitting next to a budget model — so the tier
        most likely to need failover got none.
        """
        assert substitutes._class_compatible(0.57, 2, 0.26) is True

    def test_a_much_pricier_substitute_still_fails_the_class_check(self):
        """Cheaper is always fine; wildly more expensive is still a different
        product, whatever the multiplier happens to allow."""
        assert substitutes._class_compatible(0.26, 1, 6.60) is False

    def test_a_shared_key_customer_gets_the_cross_vendor_half(self):
        """D2a: no OpenRouter key means no OpenRouter leg — but the
        cross-vendor leg must still be there, on our own keys, inside the
        existing tier cap."""
        registry = _realistic_registry()
        registry["glm-5.3-flash"] = _Cfg("glm-5.3-flash", provider="glm",
                                         cin=0.00015, cout=0.0005)
        registry["deepseek-flash"] = _Cfg("deepseek-flash", provider="deepseek",
                                          cin=0.0003, cout=0.0012)
        chain = substitutes.chain_for(
            "deepseek-flash", registry=registry,
            ctx=substitutes.FailoverContext(enabled=True,
                                            openrouter_funded=False))
        assert chain, "a shared-key customer must still fail over"
        assert all(s.kind != substitutes.KIND_SAME_MODEL_OPENROUTER
                   for s in chain)
        assert any(s.kind == substitutes.KIND_SIBLING_VENDOR for s in chain)

    def test_every_committed_entry_points_at_registered_models(self):
        """The table and the harness registry must not drift apart.

        A mapping to an id that core/config.py does not define is a chain that
        silently cannot fire — the failure mode this whole plan removes.
        """
        from model_harness.core.config import DEFAULT_PROVIDERS

        known = {c.model_id for c in DEFAULT_PROVIDERS}
        problems: list[str] = []
        for model_id, entry in (substitutes.table().get("models") or {}).items():
            if model_id not in known:
                problems.append(f"direct model not registered: {model_id}")
            for sib in entry.get("siblings") or []:
                if sib.get("id") not in known:
                    problems.append(f"{model_id} -> unknown sibling {sib.get('id')}")
        assert not problems, problems

    def test_the_chain_never_contains_the_model_we_started_with(self):
        ctx = substitutes.FailoverContext(enabled=True, openrouter_funded=True,
                                          chain_limit=9)
        for model_id in (substitutes.table().get("models") or {}):
            chain = substitutes.chain_for(model_id,
                                          registry=_realistic_registry(),
                                          ctx=ctx)
            assert all(s.model_id != model_id for s in chain)


class _HttpError(Exception):
    def __init__(self, status, message="provider said no", body=None):
        super().__init__(message)
        self.status_code = status
        self.body = body


def _connection_error(message="Connection error."):
    """An exception shaped like the SDK's APIConnectionError (name-matched)."""
    return type("APIConnectionError", (Exception,), {})(message)


class TestFailurePolicy:
    """Which failures justify trying another provider."""

    @pytest.mark.parametrize("status,kind", [
        (500, failures.TRANSPORT),
        (502, failures.TRANSPORT),
        (503, failures.TRANSPORT),
        (504, failures.TRANSPORT),
        (429, failures.RATE_LIMIT),
        (402, failures.QUOTA),
        (404, failures.MODEL_MISSING),
    ])
    def test_retryable_statuses(self, status, kind):
        failure = failures.classify(_HttpError(status))
        assert failure.kind == kind
        assert failure.retryable, f"{status} should fail over"

    @pytest.mark.parametrize("status", [401, 403])
    def test_a_broken_credential_never_fails_over(self, status):
        """Failing over here would hide an operator problem behind an app that
        still looks like it works — the shape of the billing bug."""
        failure = failures.classify(_HttpError(status, "Invalid API key"))
        assert failure.kind == failures.AUTH
        assert not failure.retryable

    def test_an_exhausted_plan_on_401_is_quota_not_auth(self):
        """Measured on our own Alibaba setup: a lapsed coding-plan key answers
        401 'Incorrect API key provided'. A customer in that state must still
        get the failover that exists for it."""
        failure = failures.classify(_HttpError(
            401, "Incorrect API key provided — insufficient quota"))
        assert failure.kind == failures.QUOTA
        assert failure.retryable

    def test_a_malformed_request_never_fails_over(self):
        """Our bug. A substitute gets the same 400."""
        failure = failures.classify(_HttpError(400, "invalid request body"))
        assert failure.kind == failures.BAD_REQUEST
        assert not failure.retryable

    def test_a_context_overflow_never_fails_over(self):
        """Silently moving to a bigger window is a model substitution the user
        did not ask for; report it instead."""
        failure = failures.classify(_HttpError(
            400, "This model's maximum context length is 128000 tokens"))
        assert failure.kind == failures.CONTEXT
        assert not failure.retryable

    def test_a_safety_refusal_never_fails_over(self):
        """Retrying a refusal elsewhere is routing around a safety outcome."""
        failure = failures.classify(_HttpError(
            400, "Your request was rejected by our content policy"))
        assert failure.kind == failures.CONTENT
        assert not failure.retryable

    def test_a_connection_error_fails_over(self):
        failure = failures.classify(_connection_error())
        assert failure.kind == failures.TRANSPORT
        assert failure.retryable

    def test_an_unknown_failure_does_not_fail_over(self):
        """Allow-list, not deny-list: silence is not permission."""
        failure = failures.classify(RuntimeError("something odd happened"))
        assert failure.kind == failures.UNKNOWN
        assert not failure.retryable

    def test_should_failover_returns_the_classification(self):
        ok, failure = failures.should_failover(_HttpError(503))
        assert ok and failure.kind == failures.TRANSPORT
        ok, failure = failures.should_failover(_HttpError(401, "Invalid API key"))
        assert not ok and failure.kind == failures.AUTH

    def test_classify_never_raises_on_a_hostile_exception(self):
        class Exploding(Exception):
            @property
            def status_code(self):  # noqa: D401 - deliberately hostile
                raise RuntimeError("boom")

            def __str__(self):
                raise RuntimeError("boom")

        # A classifier that raises on the failure path turns a provider outage
        # into a crash, which is the opposite of its purpose.
        failure = failures.classify(Exploding())
        assert failure.kind in (failures.UNKNOWN, failures.TRANSPORT)
