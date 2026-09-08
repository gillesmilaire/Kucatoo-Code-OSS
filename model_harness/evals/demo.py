"""
Offline demo support for the eval harness.

Builds a fully offline agent factory for the bundled demo suite: real
ReActAgent instances (model_harness.agents) wired to a scripted fake
adapter and a fake tool system — the same injection pattern used by
tests/test_compaction.py (``agent._get_adapter = lambda ...: fake``).

Nothing here touches the network or provider APIs. The per-task script
lives in the suite JSON under each task's ``demo`` key::

    "demo": {
      "agent_max_steps": 6,            # optional, default 6
      "responses": [                   # popped one per model call
        {"text": "thinking...", "tool_call": {"name": "search_web",
                                              "args": {"q": "..."}}},
        {"text": "FINAL_ANSWER: ..."}
      ]
    }
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

from model_harness.agents.dtos import AgentStep  # noqa: F401  (re-exported for demos)
from model_harness.agents.react import ReActAgent
from model_harness.evals.dataset import (
    DEFAULT_SUITE_PATH,
    load_suite,
    load_suite_split,
)
from model_harness.evals.dtos import GoldenExample, GoldenSuite, SuiteResult
from model_harness.evals.judge import RubricJudge
from model_harness.evals.runner import EvalRunner

DEMO_TOKENS_PER_CALL = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}


class StubHarness:
    """Minimal harness stub: default model + empty provider registry."""

    def __init__(self, model_id: str = "demo-model") -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry: dict = {}


@dataclass
class FakeToolResult:
    success: bool
    output: Any = None
    error: Optional[str] = None


class FakeToolSystem:
    """Offline tool system: every known tool returns a canned success."""

    def __init__(self, tool_names: list[str]):
        self._names = list(tool_names)
        self.calls: list[tuple[str, dict]] = []

    def get_openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"Fake {name} tool (offline eval demo).",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in self._names
        ]

    async def execute_tool(self, name: str, **kwargs: Any) -> FakeToolResult:
        self.calls.append((name, dict(kwargs)))
        if name not in self._names:
            return FakeToolResult(False, error=f"Unknown tool '{name}'")
        return FakeToolResult(
            True,
            output={"tool": name, "args": kwargs, "result": f"fake {name} result"},
        )


class ScriptedAdapter:
    """Offline chat adapter: pops scripted responses per model call."""

    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append(list(messages or []))
        if self._responses:
            spec = self._responses.pop(0)
        else:
            spec = {"text": "FINAL_ANSWER: (script exhausted) demo answer"}
        tool_calls = []
        tc = spec.get("tool_call")
        if tc:
            tool_calls.append({
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": json.dumps(tc.get("args", {})),
                },
            })
        tokens = dict(DEMO_TOKENS_PER_CALL)
        tokens["total_tokens"] = tokens["prompt_tokens"] + tokens["completion_tokens"]
        return {
            "content": spec.get("text", ""),
            "tool_calls": tool_calls,
            "token_usage": tokens,
        }


class OfflineJudgeAdapter:
    """Deterministic stand-in judge for the offline demo (NOT a real judge).

    Scores by output shape only — a real judge run injects a mesh adapter
    bound to a configured provider instead.
    """

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        output = ""
        for msg in messages or []:
            if msg.get("role") == "user":
                output = msg.get("content", "")
        # Crude but deterministic: substantive-looking outputs score 5.
        score = 5 if len(output) > 200 else (3 if output.strip() else 1)
        return {
            "content": json.dumps({
                "score": score,
                "rationale": "offline heuristic demo judge (not a model)",
            }),
            "tool_calls": [],
            "token_usage": dict(DEMO_TOKENS_PER_CALL),
        }


def build_demo_agent_factory(suite: GoldenSuite):
    """Build an AgentFactory producing scripted ReActAgents for the suite.

    Each task's ``demo.responses`` script drives the fake adapter; the
    fake tool system exposes exactly the tools the script calls.
    """
    tool_names: list[str] = []
    for task in suite.tasks:
        for resp in (task.demo or {}).get("responses", []):
            tc = resp.get("tool_call")
            if tc and tc["name"] not in tool_names:
                tool_names.append(tc["name"])

    def factory(example: GoldenExample) -> ReActAgent:
        demo = example.demo or {}
        tool_system = FakeToolSystem(tool_names)
        agent = ReActAgent(
            StubHarness(),
            tool_system,
            model_id="demo-model",
            max_steps=int(demo.get("agent_max_steps", 6)),
        )
        adapter = ScriptedAdapter(demo.get("responses", []))
        agent._get_adapter = lambda model_id, a=adapter: a  # type: ignore[assignment]
        return agent

    return factory


async def run_demo(judge_enabled: bool = False, suite_path: Optional[str] = None,
                   split: str = "all") -> SuiteResult:
    """Load the bundled (or given) suite and run it fully offline."""
    path = suite_path or DEFAULT_SUITE_PATH
    suite = load_suite(path) if split == "all" else load_suite_split(path, split)
    judge = RubricJudge(OfflineJudgeAdapter()) if judge_enabled else None
    runner = EvalRunner(build_demo_agent_factory(suite), judge=judge)
    return await runner.run_suite(suite)
