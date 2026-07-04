"""
Data Transfer Objects (DTOs) for the Agent Framework (Phase 3).

Defines:
  - AgentStatus: State-machine enum for agent lifecycle
  - AgentStep:   A single reasoning step (think → act → observe)
  - AgentState:  Persistent state across an agent run
  - ModelResponse: Response from a chat model call
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional


# ================================================================
# Enums
# ================================================================

class AgentStatus(str, Enum):
    """Agent lifecycle states (AC-3.15 state machine)."""

    IDLE = "idle"
    THINKING = "thinking"
    ACTING = "acting"
    OBSERVING = "observing"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"


# Valid state transitions for AC-3.15
VALID_TRANSITIONS: dict[AgentStatus, set[AgentStatus]] = {
    AgentStatus.IDLE: {AgentStatus.THINKING},
    AgentStatus.THINKING: {
        AgentStatus.ACTING,
        AgentStatus.OBSERVING,
        AgentStatus.COMPLETED,
        AgentStatus.FAILED,
    },
    AgentStatus.ACTING: {
        AgentStatus.OBSERVING,
        AgentStatus.PAUSED,
        AgentStatus.FAILED,
    },
    AgentStatus.OBSERVING: {AgentStatus.THINKING, AgentStatus.COMPLETED, AgentStatus.FAILED},
    AgentStatus.PAUSED: {AgentStatus.ACTING, AgentStatus.FAILED},
    AgentStatus.COMPLETED: set(),
    AgentStatus.FAILED: set(),
}


# ================================================================
# Core DTOs
# ================================================================

@dataclass
class ModelResponse:
    """Response from a chat model call.

    Encapsulates both text content and structured tool-call requests
    returned by the model.
    """

    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model_used: str = ""

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0

    def to_dict(self) -> dict:
        return {
            "content": self.content,
            "tool_calls": list(self.tool_calls),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "model_used": self.model_used,
        }


@dataclass
class AgentStep:
    """A single step in the agent's reasoning chain.

    Each step captures one full cycle: THINK → ACT → OBSERVE.
    """

    step_number: int
    thought: str = ""
    action: Optional[str] = None
    action_input: Optional[dict] = None
    observation: Optional[str] = None
    output: Optional[str] = None
    status: AgentStatus = AgentStatus.THINKING
    duration_ms: float = 0.0
    token_usage: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "step_number": self.step_number,
            "thought": self.thought,
            "action": self.action,
            "action_input": self.action_input,
            "observation": self.observation,
            "output": self.output,
            "status": self.status.value if isinstance(self.status, AgentStatus) else str(self.status),
            "duration_ms": self.duration_ms,
            "token_usage": dict(self.token_usage),
        }

    @classmethod
    def from_dict(cls, d: dict) -> AgentStep:
        return cls(
            step_number=d["step_number"],
            thought=d.get("thought", ""),
            action=d.get("action"),
            action_input=d.get("action_input"),
            observation=d.get("observation"),
            output=d.get("output"),
            status=AgentStatus(d.get("status", "thinking")),
            duration_ms=d.get("duration_ms", 0.0),
            token_usage=d.get("token_usage", {}),
        )


@dataclass
class AgentState:
    """Persistent state for an agent run.

    Serializes to JSON and back without data loss (AC-3.8).
    Supports pause/resume across processes (AC-3.9).
    """

    agent_id: str = field(default_factory=lambda: f"agent_{uuid.uuid4().hex[:8]}")
    goal: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    status: AgentStatus = AgentStatus.IDLE
    steps: list[AgentStep] = field(default_factory=list)
    plan: Optional[list[str]] = None
    context: dict = field(default_factory=dict)
    memory: list[dict] = field(default_factory=list)
    total_tokens: int = 0
    total_cost: float = 0.0
    budget_exceeded: bool = False

    # ------------------------------------------------------------------
    # Mutators
    # ------------------------------------------------------------------

    def add_step(self, step: AgentStep) -> None:
        """Append a step and update aggregate counters."""
        self.steps.append(step)
        self.updated_at = datetime.now()
        self.total_tokens += step.token_usage.get("total", 0)

    def transition_to(self, new_status: AgentStatus) -> bool:
        """Attempt a state-machine transition.

        Returns True if the transition is valid, False otherwise.
        """
        current = self.status
        if new_status in VALID_TRANSITIONS.get(current, set()):
            self.status = new_status
            self.updated_at = datetime.now()
            return True
        return False

    # ------------------------------------------------------------------
    # Serialization (AC-3.8, AC-3.9, AC-3.10)
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "agent_id": self.agent_id,
            "goal": self.goal,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "status": self.status.value if isinstance(self.status, AgentStatus) else str(self.status),
            "steps": [s.to_dict() for s in self.steps],
            "plan": self.plan,
            "context": dict(self.context),
            "memory": list(self.memory),
            "total_tokens": self.total_tokens,
            "total_cost": self.total_cost,
            "budget_exceeded": self.budget_exceeded,
        }

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def save(self, path: str) -> None:
        """Save state to a file."""
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.to_json())

    @classmethod
    def from_dict(cls, d: dict) -> AgentState:
        """Deserialize from dict. Handles corrupted data gracefully (AC-3.10)."""
        try:
            created_raw = d.get("created_at")
            updated_raw = d.get("updated_at")
            created = (
                datetime.fromisoformat(created_raw)
                if isinstance(created_raw, str)
                else datetime.now()
            )
            updated = (
                datetime.fromisoformat(updated_raw)
                if isinstance(updated_raw, str)
                else datetime.now()
            )
            steps = [AgentStep.from_dict(s) for s in d.get("steps", [])]
            return cls(
                agent_id=d.get("agent_id", ""),
                goal=d.get("goal", ""),
                created_at=created,
                updated_at=updated,
                status=AgentStatus(d.get("status", "idle")),
                steps=steps,
                plan=d.get("plan"),
                context=d.get("context", {}),
                memory=d.get("memory", []),
                total_tokens=d.get("total_tokens", 0),
                total_cost=d.get("total_cost", 0.0),
                budget_exceeded=d.get("budget_exceeded", False),
            )
        except (KeyError, ValueError, TypeError) as e:
            raise ValueError(f"Corrupted state data: {e}") from e

    @classmethod
    def from_json(cls, json_str: str) -> AgentState:
        """Deserialize from JSON string (AC-3.10: handles corrupted data)."""
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            raise ValueError(f"Corrupted state JSON: {e}") from e
        return cls.from_dict(data)

    @classmethod
    def load(cls, path: str) -> AgentState:
        """Load state from a file (AC-3.10: handles corrupted files)."""
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            return cls.from_json(content)
        except (FileNotFoundError, ValueError) as e:
            raise ValueError(f"Failed to load state from {path}: {e}") from e
