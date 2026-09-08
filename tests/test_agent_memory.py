"""
Agent Episodic Memory (pipeline continuity) — Test Suite

Covers:
  - Recall injection at run start: relevant memories are retrieved via the
    harness's memory system and injected as a bounded "Relevant memory"
    block in the system context; a "recalled N memories" notice is surfaced
    on the step and recorded in state.context
  - No memory system plugged in → clean no-op
  - memory_recall_enabled=False → no recall attempt
  - Episode write on success AND on failure (deterministic payload, written
    through the memory system's store/remember API)
  - Fail-open: memory recall/store failures never break the agent run
  - AgentConfig memory fields round-trip (to_dict/from_dict)

All tests run OFFLINE — the model is a FakeAdapter with canned responses
and the memory system is a fake with the MemorySystems facade's public
interface (retrieve/store). No API keys, embeddings, or network access.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_agent_memory.py -v
"""

from __future__ import annotations

from typing import Any, Optional

from model_harness.agents.dtos import AgentConfig
from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig
from model_harness.memory.dtos import MemoryItem


# ================================================================
# Fixtures / stubs
# ================================================================


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class StubHarness:
    """Minimal harness stub; ``memory_systems`` is the plug-in slot the
    factory assigns the MemorySystems facade to."""

    def __init__(self, model_id: str = "test-model", memory: Any = None) -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry: dict[str, ProviderConfig] = {
            model_id: _provider(model_id)
        }
        self.memory_systems = memory


class FakeAdapter:
    """Offline adapter: pops scripted responses, defaults to FINAL_ANSWER."""

    def __init__(self, responses: Optional[list[str]] = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        messages = messages or []
        self.calls.append(messages)
        if self._responses:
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


class FakeMemory:
    """Fake memory system with the MemorySystems facade interface.

    ``retrieve(query=..., top_k=...)`` returns canned MemoryItems;
    ``store(content, importance=..., agent_id=..., metadata=...)`` records
    episodes. Optional failure injection for the fail-open tests.
    """

    def __init__(
        self,
        items: Optional[list[MemoryItem]] = None,
        fail_retrieve: bool = False,
        fail_store: bool = False,
    ) -> None:
        self.items = list(items or [])
        self.fail_retrieve = fail_retrieve
        self.fail_store = fail_store
        self.retrieve_calls: list[dict] = []
        self.stored: list[dict] = []

    async def retrieve(self, query: str = "", top_k: int = 5, **kwargs):
        self.retrieve_calls.append({"query": query, "top_k": top_k})
        if self.fail_retrieve:
            raise RuntimeError("retrieve backend down")
        return self.items[:top_k]

    async def store(
        self,
        content: str,
        importance: float = 0.5,
        agent_id: str = "",
        session_id: str = "",
        user_id: str = "",
        metadata: Optional[dict] = None,
        admission: str = "committed",
    ) -> str:
        if self.fail_store:
            raise RuntimeError("store backend down")
        self.stored.append({
            "content": content,
            "importance": importance,
            "agent_id": agent_id,
            "metadata": metadata or {},
            "admission": admission,
        })
        return f"mem-{len(self.stored)}"


def _agent(
    memory: Any = None,
    responses: Optional[list[str]] = None,
    **kwargs,
) -> tuple[ReActAgent, FakeAdapter]:
    """ReAct agent wired to a StubHarness (+ optional memory) and a fake
    adapter, following the test_compaction.py conventions."""
    agent = ReActAgent(
        StubHarness(memory=memory), None, model_id="test-model", **kwargs
    )
    fake = FakeAdapter(responses=responses)
    agent._get_adapter = lambda model_id: fake  # type: ignore[assignment]
    return agent, fake


async def _run(agent: ReActAgent, goal: str = "Answer a simple question"):
    steps = []
    async for step in agent.run(goal):
        steps.append(step)
    return steps


# ================================================================
# (a) Recall injection at run start
# ================================================================


class TestRecallInjection:
    async def test_memories_injected_into_system_context(self):
        memory = FakeMemory(items=[
            MemoryItem(content="Previously: Paris weather is sunny"),
            MemoryItem(content="User prefers metric units"),
        ])
        agent, fake = _agent(memory)

        steps = await _run(agent, "What is the weather in Paris?")

        # The model call received a system message with the memory block.
        system_msgs = [
            c[0] for c in fake.calls if c and c[0].get("role") == "system"
        ]
        assert system_msgs
        assert any(
            "Relevant memory" in str(m.get("content", ""))
            and "Paris weather is sunny" in str(m.get("content", ""))
            for m in system_msgs
        )
        # Recall queried with the run goal and the configured top_k.
        assert memory.retrieve_calls[0]["query"] == "What is the weather in Paris?"
        assert memory.retrieve_calls[0]["top_k"] == 5
        # Run still completes normally.
        assert steps[-1].status.value == "completed"

    async def test_recall_notice_on_step_and_state(self):
        memory = FakeMemory(items=[
            MemoryItem(content="fact one"),
            MemoryItem(content="fact two"),
        ])
        agent, _ = _agent(memory)

        steps = await _run(agent)

        notices = [n for s in steps for n in s.notices]
        assert "recalled 2 memories" in notices
        record = agent.state.context["memory_recall"]
        assert record["count"] == 2
        assert record["available"] is True

    async def test_recall_happens_once_per_run(self):
        # A multi-step run (no FINAL_ANSWER on the first think) must not
        # re-query memory on every _think.
        memory = FakeMemory(items=[MemoryItem(content="a fact")])
        agent, _ = _agent(
            memory,
            responses=["thinking, no tools yet", "FINAL_ANSWER: ok"],
        )

        await _run(agent)

        assert len(memory.retrieve_calls) == 1

    async def test_recall_top_k_config_respected(self):
        memory = FakeMemory(items=[
            MemoryItem(content=f"fact {i}") for i in range(10)
        ])
        agent, _ = _agent(memory, memory_recall_top_k=2)

        await _run(agent)

        assert memory.retrieve_calls[0]["top_k"] == 2
        assert agent.state.context["memory_recall"]["count"] == 2

    async def test_empty_recall_no_block_no_notice(self):
        memory = FakeMemory(items=[])
        agent, fake = _agent(memory)

        steps = await _run(agent)

        system_msgs = [
            c[0] for c in fake.calls if c and c[0].get("role") == "system"
        ]
        assert not any(
            "Relevant memory" in str(m.get("content", "")) for m in system_msgs
        )
        assert not any("recalled" in n for s in steps for n in s.notices)
        assert agent.state.context["memory_recall"]["count"] == 0


# ================================================================
# (b) No memory system / recall disabled → no-op
# ================================================================


class TestRecallNoop:
    async def test_no_memory_system_is_noop(self):
        agent, fake = _agent(memory=None)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        record = agent.state.context.get("memory_recall")
        assert record is not None
        assert record["available"] is False
        assert record["count"] == 0
        system_msgs = [
            c[0] for c in fake.calls if c and c[0].get("role") == "system"
        ]
        assert not any(
            "Relevant memory" in str(m.get("content", "")) for m in system_msgs
        )

    async def test_recall_disabled_by_config(self):
        memory = FakeMemory(items=[MemoryItem(content="a fact")])
        agent, _ = _agent(memory, memory_recall_enabled=False)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        assert memory.retrieve_calls == []
        assert "memory_recall" not in agent.state.context


# ================================================================
# (c) Episode write on success and failure
# ================================================================


class TestEpisodeWrite:
    async def test_episode_written_on_success(self):
        memory = FakeMemory()
        agent, _ = _agent(memory)

        steps = await _run(agent, "Refactor the parser")

        assert steps[-1].status.value == "completed"
        assert len(memory.stored) == 1
        episode = memory.stored[0]
        assert episode["metadata"]["type"] == "agent_episode"
        assert episode["metadata"]["success"] is True
        assert episode["metadata"]["goal"] == "Refactor the parser"
        assert "Goal: Refactor the parser" in episode["content"]
        assert "Outcome: success" in episode["content"]
        # Recorded on the run state like compactions.
        record = agent.state.context["memory_episode"]
        assert record["written"] is True
        assert record["success"] is True

    async def test_episode_written_on_failure(self):
        # A failing tool call (no tool system wired) with max_steps=1 →
        # the run exhausts its steps and ends FAILED. (A plain text
        # response without a tool call no longer fails the run — it now
        # terminates as the final answer; see
        # tests/test_react_termination.py.)
        memory = FakeMemory()
        agent, _ = _agent(
            memory,
            responses=[{
                "content": "trying a tool",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }],
            }],
            max_steps=1,
        )

        steps = await _run(agent)

        assert steps[-1].status.value == "failed"
        assert agent.state.status.value == "failed"
        assert len(memory.stored) == 1
        episode = memory.stored[0]
        assert episode["metadata"]["success"] is False
        assert "Outcome: failure" in episode["content"]
        # Failures carry a higher importance than successes (more valuable
        # to recall later, and above the LTM promotion threshold).
        assert episode["importance"] >= 0.7
        record = agent.state.context["memory_episode"]
        assert record["written"] is True
        assert record["success"] is False

    async def test_write_disabled_by_config(self):
        memory = FakeMemory()
        agent, _ = _agent(memory, memory_write_enabled=False)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        assert memory.stored == []
        assert "memory_episode" not in agent.state.context

    async def test_no_memory_system_skips_write(self):
        agent, _ = _agent(memory=None)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        record = agent.state.context["memory_episode"]
        assert record["written"] is False

    async def test_episode_written_exactly_once(self):
        memory = FakeMemory()
        agent, _ = _agent(memory)

        await _run(agent)

        assert len(memory.stored) == 1


# ================================================================
# (d) Fail-open: memory errors never break the run
# ================================================================


class TestFailOpen:
    async def test_recall_failure_does_not_break_run(self):
        memory = FakeMemory(
            items=[MemoryItem(content="unreachable")], fail_retrieve=True
        )
        agent, fake = _agent(memory)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        # No memory block was injected, and the failure is on the record.
        system_msgs = [
            c[0] for c in fake.calls if c and c[0].get("role") == "system"
        ]
        assert not any(
            "Relevant memory" in str(m.get("content", "")) for m in system_msgs
        )
        assert "error" in agent.state.context["memory_recall"]

    async def test_store_failure_does_not_break_run(self):
        memory = FakeMemory(fail_store=True)
        agent, _ = _agent(memory)

        steps = await _run(agent)

        assert steps[-1].status.value == "completed"
        record = agent.state.context["memory_episode"]
        assert record["written"] is False
        assert "error" in record


# ================================================================
# (e) AgentConfig serialization
# ================================================================


class TestAgentConfigMemory:
    def test_defaults(self):
        cfg = AgentConfig()
        assert cfg.memory_recall_enabled is True
        assert cfg.memory_write_enabled is True
        assert cfg.memory_recall_top_k == 5

    def test_roundtrip(self):
        cfg = AgentConfig(
            memory_recall_enabled=False,
            memory_write_enabled=False,
            memory_recall_top_k=3,
        )
        d = cfg.to_dict()
        assert d["memory_recall_enabled"] is False
        assert d["memory_write_enabled"] is False
        assert d["memory_recall_top_k"] == 3
        restored = AgentConfig.from_dict(d)
        assert restored.memory_recall_enabled is False
        assert restored.memory_write_enabled is False
        assert restored.memory_recall_top_k == 3

    def test_from_dict_absent_keys_keep_defaults(self):
        cfg = AgentConfig.from_dict({})
        assert cfg.memory_recall_enabled is True
        assert cfg.memory_write_enabled is True
        assert cfg.memory_recall_top_k == 5

    def test_constructor_kwargs_defaults(self):
        agent, _ = _agent(memory=None)
        assert agent.memory_recall_enabled is True
        assert agent.memory_write_enabled is True
        assert agent.memory_recall_top_k == 5
