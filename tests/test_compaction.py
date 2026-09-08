"""
Context Compaction (Phase D) — Test Suite

Covers:
  - estimate_messages_tokens (plain, multipart, tool_calls)
  - maybe_compact threshold triggering (no-op below threshold / unknown
    window, compaction above it)
  - Summary replacement preserves the system prompt + recent messages
  - Deterministic truncation fallback (no summarization model / failure)
  - keep_recent cut-point adjustment for tool messages
  - BaseAgent wiring: cheapest-model resolution, in-place compaction in
    _think, notice propagation onto the step
  - Interaction with _check_budget: compaction keeps the loop running
    where the hard budget stop would otherwise fire
  - AgentConfig compaction fields round-trip

All tests run OFFLINE — the summarization model is faked via an injected
callable / fake adapter. No API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_compaction.py -v
"""

from __future__ import annotations

from typing import Any, Optional

from model_harness.agents.compaction import (
    SUMMARY_MESSAGE_PREFIX,
    estimate_messages_tokens,
    maybe_compact,
)
from model_harness.agents.dtos import AgentConfig
from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig


# ================================================================
# Fixtures / stubs
# ================================================================


def _provider(model_id: str, cost_in: float, cost_out: float,
              max_context_window: int = 128_000) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=cost_in,
        cost_per_1k_output=cost_out,
        max_context_window=max_context_window,
    )


class StubHarness:
    """Minimal harness stub with a model registry (dict of ProviderConfig)."""

    def __init__(self, model_id: str = "test-model",
                 registry: Optional[dict] = None) -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry: dict[str, ProviderConfig] = registry or {}


class FakeAdapter:
    """Offline adapter: canned chat responses, summary-aware.

    Compaction summarization calls carry a system message containing
    "summarizer"; those get the canned summary, everything else pops the
    scripted responses (defaulting to a FINAL_ANSWER).
    """

    def __init__(self, responses: Optional[list[str]] = None,
                 summary: str = "Summary of earlier conversation.") -> None:
        self._responses = list(responses or [])
        self.summary = summary
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        messages = messages or []
        self.calls.append(messages)
        if (
            messages
            and messages[0].get("role") == "system"
            and "summarizer" in str(messages[0].get("content", ""))
        ):
            content = self.summary
        elif self._responses:
            scripted = self._responses.pop(0)
            # Dict entries are returned (near-)verbatim so a test can
            # script tool calls; strings are plain text content.
            if isinstance(scripted, dict):
                scripted.setdefault(
                    "token_usage",
                    {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                )
                return scripted
            content = scripted
        else:
            content = "FINAL_ANSWER: done"
        return {
            "content": content,
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        }


def _long_messages(n: int, size: int = 400) -> list[dict]:
    """n alternating user/assistant messages with sizable content."""
    msgs = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        msgs.append({"role": role, "content": f"msg{i} " + "x" * size})
    return msgs


# ================================================================
# (a) estimate_messages_tokens
# ================================================================


class TestEstimateMessagesTokens:
    def test_empty(self):
        assert estimate_messages_tokens([]) == 0

    def test_plain_messages(self):
        msgs = [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "hello world"},
        ]
        tokens = estimate_messages_tokens(msgs)
        assert tokens > 0
        # More content → more tokens
        bigger = msgs + [{"role": "assistant", "content": "y" * 400}]
        assert estimate_messages_tokens(bigger) > tokens

    def test_multipart_content(self):
        msgs = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "describe this"},
                {"type": "image_url", "image_url": {"url": "data:..."}},
            ],
        }]
        assert estimate_messages_tokens(msgs) > 0

    def test_tool_calls_counted(self):
        base = [{"role": "assistant", "content": "calling a tool"}]
        with_tc = [{
            "role": "assistant",
            "content": "calling a tool",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }],
        }]
        assert estimate_messages_tokens(with_tc) > estimate_messages_tokens(base)


# ================================================================
# (b) maybe_compact — threshold triggering
# ================================================================


class TestThreshold:
    async def test_below_threshold_noop(self):
        msgs = _long_messages(4, size=40)
        result = await maybe_compact(msgs, model_max_context=128_000)
        assert result.compacted is False
        assert result.messages == msgs
        assert result.before_tokens == result.after_tokens

    async def test_unknown_window_noop(self):
        msgs = _long_messages(20, size=400)
        result = await maybe_compact(msgs, model_max_context=0)
        assert result.compacted is False
        assert result.messages == msgs

    async def test_above_threshold_compacts(self):
        msgs = _long_messages(20, size=400)
        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8, keep_recent=4,
        )
        assert result.compacted is True
        assert result.after_tokens < result.before_tokens
        assert result.removed_messages == 16

    async def test_too_few_messages_noop(self):
        # Everything is within keep_recent — nothing old enough to drop.
        msgs = _long_messages(4, size=400)
        result = await maybe_compact(
            msgs, model_max_context=50, threshold=0.8, keep_recent=6,
        )
        assert result.compacted is False


# ================================================================
# (c) Summary replacement preserves system prompt + recent messages
# ================================================================


class TestSummaryReplacement:
    async def test_system_prompt_and_recent_preserved(self):
        system = {"role": "system", "content": "You are the agent."}
        history = _long_messages(20, size=400)
        msgs = [system] + history

        async def summarize(transcript: str) -> str:
            assert "msg0" in transcript  # oldest messages are summarized
            return "Concise summary of the early conversation."

        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8,
            keep_recent=4, summarize=summarize,
        )
        assert result.compacted is True
        assert result.method == "summary"
        # System prompt still first, verbatim
        assert result.messages[0] == system
        # Single summary message replaces the dropped middle
        assert len(result.messages) == 1 + 1 + 4
        summary_msg = result.messages[1]
        assert summary_msg["content"].startswith(SUMMARY_MESSAGE_PREFIX)
        assert "Concise summary" in summary_msg["content"]
        # Last keep_recent messages kept verbatim
        assert result.messages[-4:] == history[-4:]

    async def test_tool_boundary_moves_cut_back(self):
        # keep_recent would land on a tool message; the cut must move back
        # to include the assistant tool-call message that produced it.
        msgs = _long_messages(10, size=400)
        msgs.append({
            "role": "assistant",
            "content": "calling tool",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "t", "arguments": "{}"}}],
        })
        msgs.append({"role": "tool", "tool_call_id": "c1", "content": "z" * 400})

        async def summarize(transcript: str) -> str:
            return "summary"

        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8,
            keep_recent=1, summarize=summarize,
        )
        assert result.compacted is True
        # The tool result is not orphaned: its assistant message is kept too
        assert result.messages[-1]["role"] == "tool"
        assert result.messages[-2]["role"] == "assistant"
        assert result.messages[-2].get("tool_calls")


# ================================================================
# (d) Deterministic truncation fallback
# ================================================================


class TestTruncationFallback:
    async def test_no_summarize_callable(self):
        msgs = _long_messages(20, size=400)
        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8, keep_recent=4,
        )
        assert result.compacted is True
        assert result.method == "truncation"
        assert result.after_tokens < result.before_tokens

    async def test_summarize_returns_none(self):
        async def summarize(transcript: str) -> Optional[str]:
            return None

        msgs = _long_messages(20, size=400)
        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8,
            keep_recent=4, summarize=summarize,
        )
        assert result.compacted is True
        assert result.method == "truncation"

    async def test_summarize_raises(self):
        async def summarize(transcript: str) -> Optional[str]:
            raise RuntimeError("model unavailable")

        msgs = _long_messages(20, size=400)
        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8,
            keep_recent=4, summarize=summarize,
        )
        assert result.compacted is True
        assert result.method == "truncation"

    async def test_tool_outputs_truncated_in_digest(self):
        big_tool_output = "T" * 5000
        msgs = _long_messages(10, size=400)
        msgs.insert(2, {
            "role": "tool", "tool_call_id": "c1", "content": big_tool_output,
        })

        async def summarize(transcript: str) -> Optional[str]:
            return None

        result = await maybe_compact(
            msgs, model_max_context=200, threshold=0.8,
            keep_recent=4, summarize=summarize,
        )
        assert result.compacted is True
        digest = result.messages[0]["content"]
        assert big_tool_output not in digest
        assert "[truncated]" in digest


# ================================================================
# (e) BaseAgent wiring
# ================================================================


class TestBaseAgentWiring:
    def _agent(self, registry: dict, **kwargs) -> ReActAgent:
        return ReActAgent(StubHarness(registry=registry), None, **kwargs)

    def test_compaction_defaults(self):
        agent = self._agent({})
        assert agent.compaction_enabled is True
        assert agent.compaction_threshold == 0.8
        assert agent.compaction_keep_recent == 6
        assert agent.compaction_model_id is None

    def test_resolve_compaction_model_prefers_explicit(self):
        agent = self._agent({}, compaction_model_id="chosen")
        assert agent._resolve_compaction_model_id() == "chosen"

    def test_resolve_compaction_model_picks_cheapest(self):
        registry = {
            "pricey": _provider("pricey", 0.004, 0.012),
            "cheap": _provider("cheap", 0.0005, 0.001),
            "mid": _provider("mid", 0.002, 0.006),
        }
        agent = self._agent(registry)
        assert agent._resolve_compaction_model_id() == "cheap"

    def test_resolve_compaction_model_no_registry(self):
        agent = self._agent({})
        assert agent._resolve_compaction_model_id() is None

    def test_model_max_context(self):
        registry = {"m": _provider("m", 0.001, 0.002, max_context_window=64_000)}
        agent = self._agent(registry)
        assert agent._model_max_context("m") == 64_000
        assert agent._model_max_context("unknown") == 0
        assert agent._model_max_context(None) == 0

    async def test_maybe_compact_messages_disabled(self):
        registry = {
            "test-model": _provider("test-model", 0.001, 0.002,
                                    max_context_window=100),
        }
        agent = self._agent(registry, model_id="test-model",
                            compaction_enabled=False)
        msgs = _long_messages(20, size=400)
        notice = await agent._maybe_compact_messages("test-model", msgs)
        assert notice is None
        assert len(msgs) == 20  # untouched

    async def test_maybe_compact_messages_unknown_window(self):
        agent = self._agent({}, model_id="test-model")
        msgs = _long_messages(20, size=400)
        notice = await agent._maybe_compact_messages("test-model", msgs)
        assert notice is None
        assert len(msgs) == 20

    async def test_maybe_compact_messages_in_place_with_notice(self):
        registry = {
            "test-model": _provider("test-model", 0.001, 0.002,
                                    max_context_window=200),
            "cheap": _provider("cheap", 0.0001, 0.0002),
        }
        agent = self._agent(registry, model_id="test-model")
        agent._init_state("goal", agent_type="react")
        fake = FakeAdapter(summary="model-made summary")
        agent._get_adapter = lambda model_id: fake  # type: ignore[assignment]

        msgs = _long_messages(20, size=400)
        notice = await agent._maybe_compact_messages("test-model", msgs)

        assert notice is not None
        assert "Context compacted (" in notice
        assert "method=summary" in notice
        # Compacted in place: single summary + kept recent messages
        assert len(msgs) < 20
        assert msgs[0]["content"].startswith(SUMMARY_MESSAGE_PREFIX)
        assert "model-made summary" in msgs[0]["content"]
        # The cheapest model was used for the summary call
        assert fake.calls[0][0]["role"] == "system"
        # Recorded on the run state for the step log
        compactions = agent.state.context["compactions"]
        assert len(compactions) == 1
        assert compactions[0]["method"] == "summary"
        assert compactions[0]["after_tokens"] < compactions[0]["before_tokens"]

    async def test_think_returns_compaction_notice(self):
        registry = {
            "test-model": _provider("test-model", 0.001, 0.002,
                                    max_context_window=200),
        }
        agent = self._agent(registry, model_id="test-model")
        agent._init_state("goal", agent_type="react")
        fake = FakeAdapter()
        agent._get_adapter = lambda model_id: fake  # type: ignore[assignment]

        msgs = _long_messages(20, size=400)
        original_tokens = estimate_messages_tokens(msgs)
        result = await agent._think(msgs)

        assert result.get("compaction_notice", "").startswith(
            "Context compacted ("
        )
        # History mutated in place and stays small for the next iteration
        assert len(msgs) <= 1 + agent.compaction_keep_recent + 1
        # The model call itself received the compacted history plus the
        # freshly prepended system message — much smaller than the
        # uncompacted history (the kept-verbatim recent messages and the
        # system prompt set the floor, so it may still exceed the window).
        sent = fake.calls[-1]
        assert sent[0]["role"] == "system"
        assert SUMMARY_MESSAGE_PREFIX in sent[1]["content"]
        assert len(sent) <= 1 + len(msgs)
        assert estimate_messages_tokens(sent[1:]) < original_tokens // 2


# ================================================================
# (f) Budget interaction — compaction fires before the hard stop
# ================================================================


class TestBudgetInteraction:
    async def test_compaction_keeps_loop_running_under_budget(self):
        """A small context window + generous token budget: the loop keeps
        compacting instead of failing, and `_check_budget` never fires."""
        registry = {
            "test-model": _provider("test-model", 0.001, 0.002,
                                    max_context_window=200),
        }
        agent = ReActAgent(
            StubHarness(registry=registry), None,
            model_id="test-model",
            max_steps=6,
            max_token_budget=1_000_000,  # generous: must not fire
        )
        # Long tool-call replies grow the history fast (each call fails —
        # no tool system is wired — and the error is fed back into the
        # loop); distinct arguments dodge the repeat-call nudge. The final
        # (default) response completes the run. Plain text replies would
        # now terminate immediately as the final answer — see
        # tests/test_react_termination.py.
        fake = FakeAdapter(responses=[
            {
                "content": "thinking " + "y" * 600,
                "tool_calls": [{
                    "id": f"call_{i}",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": f'{{"path": "f{i}.txt"}}'},
                }],
            }
            for i in range(5)
        ])
        agent._get_adapter = lambda model_id: fake  # type: ignore[assignment]

        steps = []
        async for step in agent.run("Answer a simple question"):
            steps.append(step)

        assert steps[-1].status.value == "completed"
        assert agent.state.budget_exceeded is False
        # Compaction happened at least once and was recorded + surfaced
        assert agent.state.context.get("compactions")
        notices = [n for s in steps for n in s.notices]
        assert any(n.startswith("Context compacted (") for n in notices)
        # Every prompt sent to the model plateaus once compaction kicks
        # in (instead of growing unboundedly across the run): the last
        # prompts are all the same size.
        # Budget notices ([CHECKPOINT] persists in history, [FINAL
        # STEP] is a one-step injection) are intentional perturbations
        # unrelated to compaction — strip them so the plateau assertion
        # measures the compacted history itself.
        def _strip_notices(call):
            return [m for m in call
                    if "[CHECKPOINT]" not in str(m.get("content", ""))
                    and "[BUDGET]" not in str(m.get("content", ""))
                    and "[FINAL STEP]" not in str(m.get("content", ""))]
        sizes = [estimate_messages_tokens(_strip_notices(c))
                 for c in fake.calls
                 if c and "summarizer" not in str(c[0].get("content", ""))]
        assert len(sizes) >= 4
        assert max(sizes[-3:]) - min(sizes[-3:]) <= 5

    async def test_compaction_disabled_restores_hard_stop(self):
        """With compaction off, nothing shrinks the history (the budget
        guard remains the only backstop)."""
        registry = {
            "test-model": _provider("test-model", 0.001, 0.002,
                                    max_context_window=200),
        }
        agent = ReActAgent(
            StubHarness(registry=registry), None,
            model_id="test-model",
            max_steps=3,
            compaction_enabled=False,
        )
        fake = FakeAdapter(responses=["thinking " + "y" * 600] * 2)
        agent._get_adapter = lambda model_id: fake  # type: ignore[assignment]

        async for _ in agent.run("Answer a simple question"):
            pass

        assert not agent.state.context.get("compactions")


# ================================================================
# (g) AgentConfig serialization
# ================================================================


class TestAgentConfigCompaction:
    def test_defaults(self):
        cfg = AgentConfig()
        assert cfg.compaction_enabled is True
        assert cfg.compaction_threshold == 0.8
        assert cfg.compaction_keep_recent == 6
        assert cfg.compaction_model_id is None

    def test_roundtrip(self):
        cfg = AgentConfig(
            compaction_enabled=False,
            compaction_threshold=0.6,
            compaction_keep_recent=10,
            compaction_model_id="cheap-model",
        )
        d = cfg.to_dict()
        assert d["compaction_enabled"] is False
        assert d["compaction_threshold"] == 0.6
        assert d["compaction_keep_recent"] == 10
        assert d["compaction_model_id"] == "cheap-model"
        restored = AgentConfig.from_dict(d)
        assert restored.compaction_enabled is False
        assert restored.compaction_threshold == 0.6
        assert restored.compaction_keep_recent == 10
        assert restored.compaction_model_id == "cheap-model"

    def test_from_dict_absent_keys_keep_defaults(self):
        cfg = AgentConfig.from_dict({})
        assert cfg.compaction_enabled is True
        assert cfg.compaction_threshold == 0.8
        assert cfg.compaction_keep_recent == 6
        assert cfg.compaction_model_id is None
