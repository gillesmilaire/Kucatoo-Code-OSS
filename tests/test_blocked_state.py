"""
BLOCKED terminal state — stopping discipline.

The agent may decline to claim completion (verification impossible or
objective underspecified) via a line-start "BLOCKED:" (ReAct) or a
reflection next_action of "blocked" (Reflective). Both end the run with
stop_reason="blocked" — a legitimate outcome, not a failure, and NOT
overridden by the file-action write guard.
"""

from __future__ import annotations

from typing import Any, Optional

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.core.config import ProviderConfig


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class StubHarness:
    def __init__(self, model_id: str = "test-model") -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry = {model_id: _provider(model_id)}
        self.memory_systems = None


class FakeAdapter:
    """Offline adapter: pops scripted responses (test_compaction.py style)."""

    def __init__(self, responses: Optional[list[Any]] = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append(messages or [])
        if self._responses:
            scripted = self._responses.pop(0)
            if isinstance(scripted, dict):
                scripted.setdefault(
                    "token_usage",
                    {"prompt_tokens": 10, "completion_tokens": 5,
                     "total_tokens": 15},
                )
                return scripted
            content = scripted
        else:
            content = "FINAL_ANSWER: done"
        return {
            "content": content,
            "tool_calls": [],
            "token_usage": {"prompt_tokens": 10, "completion_tokens": 5,
                            "total_tokens": 15},
        }


def _react(responses):
    agent = ReActAgent(StubHarness(), None, model_id="test-model")
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    return agent, fake


def _reflective(responses):
    agent = ReflectiveAgent(StubHarness(), None, model_id="test-model")
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    return agent, fake


async def _run(agent, goal):
    steps = []
    async for step in agent.run(goal):
        steps.append(step)
    return steps


class TestReactBlocked:
    async def test_blocked_prefix_terminates_with_reason(self):
        agent, _ = _react([
            "BLOCKED: no test suite exists — Verified: pages read; "
            "Not verified: code correctness",
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")

    async def test_blocked_not_overridden_by_file_guard(self):
        # A file-creation goal without a write would normally trigger the
        # guard — but declining completion because the write can't be
        # verified is legitimate and must pass through.
        agent, _ = _react([
            "BLOCKED: cannot verify the deliverable — the PDF is "
            "password-protected, so a faithful summary cannot be written",
        ])
        steps = await _run(agent, "Write summary.md of the report")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "password-protected" in (steps[-1].output or "")

    async def test_final_answer_unaffected(self):
        agent, _ = _react(["FINAL_ANSWER: all good"])
        await _run(agent, "Say hi")
        assert agent.state.stop_reason == "completed"


class TestReflectiveBlocked:
    async def test_blocked_reflection_terminates_with_reason(self):
        agent, _ = _reflective([
            # Step 1: a real tool call (reflection only runs after an action).
            {"content": "Let me check for tests.",
             "tool_calls": [{"name": "list_files",
                             "arguments": {"pattern": "*tests*"}}]},
            # Step 2: the reflection declares blocked.
            '{"assessment": "failure", "reasoning": "no verifier available",'
            ' "next_action": "blocked",'
            ' "revised_approach": "Verified: file read. Not verified: '
            'behavior, because no tests exist."}',
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")

    async def test_blocked_prefix_without_tool_call(self):
        agent, _ = _reflective([
            "BLOCKED: no test suite exists — Verified: pages read; "
            "Not verified: code correctness",
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "blocked"
        assert agent.state.status == AgentStatus.COMPLETED
        assert "Not verified" in (steps[-1].output or "")


REPEAT_LINE = (
    "[TOOL RESULT]: Let me read the remaining files to complete my "
    "understanding."
)


class TestLooksDegenerate:
    def test_three_consecutive_lines_is_degenerate(self):
        assert ReActAgent._looks_degenerate("\n".join([REPEAT_LINE] * 3))

    def test_two_copies_is_not(self):
        assert not ReActAgent._looks_degenerate(
            "\n".join([REPEAT_LINE] * 2)
        )

    def test_normal_thought_is_not(self):
        assert not ReActAgent._looks_degenerate(
            "Let me read the files.\n\nThen I will check the tests."
        )

    def test_short_repeated_lines_do_not_trigger(self):
        # Short artifacts (divider lines, "ok", bullet markers) repeat
        # legitimately; the >=15-char floor protects them.
        assert not ReActAgent._looks_degenerate("ok\n" * 100)

    def test_interleaved_repeats_must_dominate(self):
        # 10 repeats scattered through 30 lines with never 3 in a row is
        # quoting, not a loop — the dominance fallback must reject it.
        filler = [f"Line {i} of the analysis." for i in range(20)]
        lines = []
        fi = 0
        for _ in range(10):
            lines.append(filler[fi]); lines.append(filler[fi + 1])
            fi += 2
            lines.append(REPEAT_LINE)
        assert not ReActAgent._looks_degenerate("\n".join(lines))

    def test_interleaved_loop_still_detected(self):
        # A/B/A/B alternation defeats consecutive detection; the dominance
        # fallback must catch it.
        lines = []
        for _ in range(10):
            lines.append(REPEAT_LINE)
            lines.append("Then I will read the next file in the list.")
        assert ReActAgent._looks_degenerate("\n".join(lines))

    def test_huge_thought_is_degenerate(self):
        thought = ("a" * 2000 + "\n") * 60  # 120k chars
        assert ReActAgent._looks_degenerate(thought)

    def test_normalized_variants_still_detected(self):
        # Whitespace/case drift defeats exact-equality dedup; the
        # normalized consecutive run must still catch the loop.
        lines = []
        for i in range(12):
            line = REPEAT_LINE if i % 2 == 0 else REPEAT_LINE.lower()
            lines.append(line if i % 3 else "  " + line + "  ")
        assert ReActAgent._looks_degenerate("\n".join(lines))


class TestReflectiveDegeneracyGuard:
    async def test_repetition_loop_aborts_with_reason(self):
        # 2026-09-04 18:39 live run: one line echoed hundreds of times in a
        # single think round until the wall-clock cap. The guard must abort
        # at the first degenerate round with an honest, non-resumable stop.
        agent, _ = _reflective([
            # Engine think #1: a real tool call so the loop continues.
            {"content": "Let me check the files.",
             "tool_calls": [{"name": "list_files",
                             "arguments": {"pattern": "*"}}]},
            # Reflect think (post_observe): non-JSON → falls back to
            # "continue", so the engine reaches think #2.
            "reflection in progress",
            # Engine think #2: the think collapses into a repetition loop.
            {"content": "\n".join([REPEAT_LINE] * 12), "tool_calls": []},
        ])
        steps = await _run(agent, "Check the code")
        assert agent.state.stop_reason == "degenerate_loop"
        assert agent.state.status == AgentStatus.FAILED
        assert "repetition loop" in (steps[-1].output or "")
        assert "repetition loop truncated" in (steps[-1].thought or "")
        assert len(steps[-1].thought or "") < 5000
