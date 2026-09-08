"""Coding-plan kimi badge: clean known-answer, no dead-endpoint spam."""
from model_harness.core import balance as bal


class TestCodingPlanShortCircuit:
    def test_marker_detected_from_api_base(self):
        class Cfg:
            provider = "kimi"
            api_base = "https://api.kimi.com/v1"
            def get_api_key(self):
                return "sk-coding"

        keys = bal.providers_with_keys({"m": Cfg()})
        assert keys["kimi"].startswith("coding-plan:")

    def test_platform_kimi_unmarked(self):
        class Cfg:
            provider = "kimi"
            api_base = "https://api.moonshot.ai/v1"
            def get_api_key(self):
                return "sk-platform"

        keys = bal.providers_with_keys({"m": Cfg()})
        assert keys["kimi"] == "sk-platform"

    def test_coding_plan_entry_no_network(self):
        calls = []

        def fetch_fn(url, key):  # must never be called for kimi
            calls.append(url)
            return 200, {}, None

        out = bal.fetch_provider_balances(
            {"kimi": "coding-plan:sk-x"}, refresh=True, fetch_fn=fetch_fn,
        )
        e = out["kimi"]
        assert e["ok"] and e["source"] == "coding-plan"
        assert e["balance"] is None and "coding plan" in e["note"].lower()
        assert calls == []
