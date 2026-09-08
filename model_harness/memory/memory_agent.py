"""
MemoryAwareAgent (Phase 4) — Integration bridge between memory and agents.

Wraps any BaseAgent from Phase 3 and injects memory context into each
reasoning cycle. This implements AC-4.22 (memory integration into agent loop).

Design: Decorator pattern. The MemoryAwareAgent delegates the actual
reasoning to the wrapped agent, but pre-pends memory context to the
prompt and stores the results in memory.
"""

from __future__ import annotations

import logging
from typing import Any

from model_harness.memory.dtos import MemoryItem
from model_harness.memory.manager import MemoryManager

logger = logging.getLogger(__name__)


class MemoryAwareAgent:
    """Agent wrapper that adds memory context to reasoning cycles.

    Usage:
        base_agent = ReActAgent(config, chat_adapter, tool_system)
        memory_agent = MemoryAwareAgent(
            agent=base_agent,
            memory=memory_manager,
            agent_id="react_1",
            session_id="sess_1",
        )
        result = await memory_agent.run("Review the auth module")

    The MemoryAwareAgent:
      1. Before running: injects relevant memories into the prompt
      2. After running: stores the task + result in memory
      3. Promotes high-importance outcomes to higher tiers
    """

    def __init__(
        self,
        agent: Any,
        memory: MemoryManager,
        agent_id: str = "default",
        session_id: str = "default",
        user_id: str = "",
        memory_top_k: int = 5,
        max_context_tokens: int = 2_000,
    ):
        self.agent = agent
        self.memory = memory
        self.agent_id = agent_id
        self.session_id = session_id
        self.user_id = user_id
        self.memory_top_k = memory_top_k
        self.max_context_tokens = max_context_tokens

    async def run(self, task: str, **kwargs) -> Any:
        """Run the wrapped agent with memory context injection.

        Args:
            task: The task or question for the agent.
            **kwargs: Passed through to the wrapped agent's run().

        Returns:
            The wrapped agent's AgentRunResult.
        """
        # 1. Retrieve relevant memories
        memories = await self.memory.recall(
            query=task,
            top_k=self.memory_top_k,
            agent_id=self.agent_id,
            session_id=self.session_id,
            user_id=self.user_id,
        )

        # 2. Build augmented prompt with memory context
        memory_context = self._build_memory_prompt(memories)
        augmented_task = f"{memory_context}\n\nTask: {task}" if memory_context else task

        # 3. Run the wrapped agent with the augmented prompt
        result = await self.agent.run(augmented_task, **kwargs)

        # 4. Store the interaction in memory
        importance = self._estimate_importance(task, result)

        content = f"Task: {task}\n"
        if hasattr(result, "answer"):
            content += f"Answer: {result.answer}\n"
        if hasattr(result, "steps") and result.steps:
            content += f"Steps: {len(result.steps)}"

        await self.memory.remember(
            content=content,
            importance=importance,
            agent_id=self.agent_id,
            session_id=self.session_id,
            user_id=self.user_id,
            metadata={"task": task},
        )

        logger.debug(
            "MemoryAwareAgent stored interaction (importance=%.2f)", importance
        )
        return result

    def _build_memory_prompt(self, memories: list[MemoryItem]) -> str:
        """Build a memory context string for prompt injection.

        Returns empty string if no relevant memories found.
        """
        if not memories:
            return ""

        lines = ["[Relevant memories from previous interactions]"]
        for item in memories[: self.memory_top_k]:
            lines.append(f"- {item.content[:200]}")

        return "\n".join(lines)

    def _estimate_importance(self, task: str, result: Any) -> float:
        """Estimate the importance of a memory based on task and result.

        Higher importance for:
          - Tasks with more steps (more complex)
          - Tasks containing keywords like 'critical', 'important', 'key'
          - Results with more content (more information)
        """
        importance = 0.3  # baseline

        # Task length signal
        if len(task) > 200:
            importance += 0.1

        # Keyword signals
        critical_keywords = ["critical", "important", "key", "security", "bug", "error"]
        task_lower = task.lower()
        for kw in critical_keywords:
            if kw in task_lower:
                importance += 0.1
                break

        # Result complexity signal
        if hasattr(result, "steps") and result.steps:
            importance += min(0.2, len(result.steps) * 0.05)

        return min(1.0, importance)

    # Delegate attribute access to the wrapped agent.
    # Guard against infinite recursion when ``self.agent`` itself is missing
    # (e.g. during copy/pickle/repr before __init__ has run): without the
    # guard, ``self.agent`` would re-enter ``__getattr__("agent")`` forever
    # (M10).
    def __getattr__(self, name: str) -> Any:
        if name == "agent":
            raise AttributeError(name)
        return getattr(self.agent, name)
