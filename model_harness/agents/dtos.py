"""
Data Transfer Objects for the Agent Framework (Phase 3).

Defines the core data structures used across all agent types:
  - AgentStatus: State-machine enum for agent lifecycle
  - AgentStep: A single reasoning step (think → act → observe)
  - AgentState: Persistent state across an agent run
  - AgentConfig: Configuration for agent instantiation
  - AgentRunResult: Aggregated result from a complete agent run

All DTOs support JSON serialization/deserialization for state persistence
(AC-3.8 through AC-3.10).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional

from model_harness.agents.modes import AgentMode, parse_mode


# ================================================================
# Enums
# ================================================================

class AgentStatus(str, Enum):
    """State-machine states for agent lifecycle (AC-3.15).

    Valid transitions:
        IDLE → THINKING
        THINKING → ACTING | OBSERVING | REFLECTING | COMPLETED | FAILED | PAUSED
        ACTING → OBSERVING
        OBSERVING → THINKING | REFLECTING | COMPLETED | FAILED
        REFLECTING → THINKING | ACTING | COMPLETED | FAILED
        COMPLETED → (terminal)
        FAILED → (terminal)
        PAUSED → THINKING (on resume)
    """

    IDLE = "idle"
    THINKING = "thinking"
    ACTING = "acting"
    OBSERVING = "observing"
    REFLECTING = "reflecting"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"

    @classmethod
    def is_valid_transition(cls, current: AgentStatus, next_: AgentStatus) -> bool:
        """Check if a state transition is valid."""
        transitions = {
            cls.IDLE: {cls.THINKING},
            cls.THINKING: {
                cls.ACTING, cls.OBSERVING, cls.REFLECTING,
                cls.COMPLETED, cls.FAILED, cls.PAUSED,
            },
            cls.ACTING: {cls.OBSERVING, cls.FAILED},
            cls.OBSERVING: {
                cls.THINKING, cls.REFLECTING,
                cls.COMPLETED, cls.FAILED,
            },
            cls.REFLECTING: {
                cls.THINKING, cls.ACTING,
                cls.COMPLETED, cls.FAILED,
            },
            cls.PAUSED: {cls.THINKING},
        }
        terminal = {cls.COMPLETED, cls.FAILED}
        if current in terminal:
            return False
        return next_ in transitions.get(current, set())


# ================================================================
# DTOs
# ================================================================

@dataclass
class AgentStep:
    """A single step in the agent's reasoning chain.

    Each step captures the full think-act-observe cycle for that
    iteration of the agent loop.
    """

    step_number: int = 0
    thought: str = ""
    action: Optional[str] = None
    action_input: Optional[dict] = None
    observation: Optional[str] = None
    output: Optional[str] = None
    status: AgentStatus = AgentStatus.THINKING
    duration_ms: float = 0.0
    token_usage: dict = field(default_factory=dict)
    error: Optional[str] = None
    # Informational notices for the step log / SSE stream (e.g. the
    # Phase D "context compacted (X → Y tokens)" notice).
    notices: list[str] = field(default_factory=list)
    model_id: Optional[str] = None

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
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
            "error": self.error,
            "notices": list(self.notices),
            "model_id": self.model_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> AgentStep:
        """Deserialize from dict."""
        status_val = d.get("status", "thinking")
        try:
            status = AgentStatus(status_val)
        except ValueError:
            status = AgentStatus.THINKING
        return cls(
            step_number=d.get("step_number", 0),
            thought=d.get("thought", ""),
            action=d.get("action"),
            action_input=d.get("action_input"),
            observation=d.get("observation"),
            output=d.get("output"),
            status=status,
            duration_ms=d.get("duration_ms", 0.0),
            token_usage=d.get("token_usage", {}),
            error=d.get("error"),
            notices=d.get("notices", []),
            model_id=d.get("model_id"),
        )


@dataclass
class MissionContract:
    """Explicit per-run contract: what "done" means for this run.

    Populated deterministically at run start (no LLM call — the "light"
    version): intent/objective are the goal verbatim, constraints and
    verification criteria are derived from the active mode policy, and
    open_questions starts empty. Injected into the system prompt and
    persisted in run state so completion is checkable and goal drift is
    visible.
    """

    intent: str = ""
    objective: str = ""
    constraints: list[str] = field(default_factory=list)
    verification_criteria: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "intent": self.intent,
            "objective": self.objective,
            "constraints": list(self.constraints),
            "verification_criteria": list(self.verification_criteria),
            "open_questions": list(self.open_questions),
        }

    @classmethod
    def from_dict(cls, d: dict) -> MissionContract:
        """Deserialize from dict (tolerates missing keys)."""
        d = d or {}
        return cls(
            intent=d.get("intent", ""),
            objective=d.get("objective", ""),
            constraints=list(d.get("constraints", [])),
            verification_criteria=list(d.get("verification_criteria", [])),
            open_questions=list(d.get("open_questions", [])),
        )


@dataclass
class AgentState:
    """Persistent state for an agent run.

    Supports JSON serialization for pause/resume and crash recovery
    (AC-3.8, AC-3.9, AC-3.10).
    """

    agent_id: str = field(
        default_factory=lambda: f"agent_{uuid.uuid4().hex[:12]}"
    )
    goal: str = ""
    agent_type: str = "react"
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    status: AgentStatus = AgentStatus.IDLE
    steps: list[AgentStep] = field(default_factory=list)
    plan: Optional[list[str]] = None
    context: dict = field(default_factory=dict)
    memory: list[dict] = field(default_factory=list)
    total_tokens: int = 0
    budget_exceeded: bool = False
    last_completed_step: int = 0
    # Why the run ended. One of: completed | max_steps | max_tokens |
    # max_time | failed | None (still running / never started). The web
    # layer surfaces this on the terminal SSE event so the UI can show a
    # clear status and a Continue button on cap-hits. Set by the agent
    # loop at every exit path.
    stop_reason: Optional[str] = None
    # The run's mission contract (see MissionContract). Set at run start
    # by BaseAgent._init_state; None for states built outside an agent run.
    mission: Optional[MissionContract] = None

    def touch(self) -> None:
        """Update the updated_at timestamp."""
        self.updated_at = datetime.now()

    def add_step(self, step: AgentStep) -> None:
        """Add a step and update aggregate tracking."""
        self.steps.append(step)
        self.total_tokens += step.token_usage.get("total_tokens", 0)
        if step.status == AgentStatus.COMPLETED:
            self.last_completed_step = step.step_number
        self.touch()

    def get_final_output(self) -> str:
        """Extract the final output from the last completed step."""
        for step in reversed(self.steps):
            if step.output:
                return step.output
        return ""

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "agent_id": self.agent_id,
            "goal": self.goal,
            "agent_type": self.agent_type,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "status": self.status.value if isinstance(self.status, AgentStatus) else str(self.status),
            "steps": [s.to_dict() for s in self.steps],
            "plan": list(self.plan) if self.plan else None,
            "context": dict(self.context),
            "memory": list(self.memory),
            "total_tokens": self.total_tokens,
            "budget_exceeded": self.budget_exceeded,
            "last_completed_step": self.last_completed_step,
            "stop_reason": self.stop_reason,
            "mission": self.mission.to_dict() if self.mission else None,
        }

    @classmethod
    def from_dict(cls, d: dict) -> AgentState:
        """Deserialize from dict."""
        status_val = d.get("status", "idle")
        try:
            status = AgentStatus(status_val)
        except ValueError:
            status = AgentStatus.IDLE

        created = d.get("created_at")
        updated = d.get("updated_at")
        try:
            created_dt = datetime.fromisoformat(created) if created else datetime.now()
        except (ValueError, TypeError):
            created_dt = datetime.now()
        try:
            updated_dt = datetime.fromisoformat(updated) if updated else datetime.now()
        except (ValueError, TypeError):
            updated_dt = datetime.now()

        return cls(
            agent_id=d.get("agent_id", f"agent_{uuid.uuid4().hex[:12]}"),
            goal=d.get("goal", ""),
            agent_type=d.get("agent_type", "react"),
            created_at=created_dt,
            updated_at=updated_dt,
            status=status,
            steps=[AgentStep.from_dict(s) for s in d.get("steps", [])],
            plan=d.get("plan"),
            context=d.get("context", {}),
            memory=d.get("memory", []),
            total_tokens=d.get("total_tokens", 0),
            budget_exceeded=d.get("budget_exceeded", False),
            last_completed_step=d.get("last_completed_step", 0),
            stop_reason=d.get("stop_reason"),
            mission=(
                MissionContract.from_dict(d["mission"])
                if d.get("mission")
                else None
            ),
        )

    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_json(cls, json_str: str) -> AgentState:
        """Deserialize from JSON string.

        Raises:
            ValueError: If the JSON is malformed or missing required fields.
        """
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid agent state JSON: {e}") from e
        return cls.from_dict(data)


@dataclass
class AgentConfig:
    """Configuration for instantiating an agent.

    Used by AgentRegistry.create() and loaded from YAML.
    """

    agent_type: str = "react"
    model_id: Optional[str] = None
    max_steps: int = 10
    max_retries: int = 3
    max_token_budget: int = 0  # 0 = unlimited
    system_prompt: Optional[str] = None
    tools: Optional[list[str]] = None
    enable_loop_detection: bool = True
    loop_threshold: int = 3
    # When True, tools marked requires_confirmation (write_file,
    # execute_python) are auto-approved during agent runs. Default False
    # keeps the safety gate on for headless/production use; interactive
    # callers (the web app, where the user is present) set this True.
    auto_confirm_tools: bool = False
    # Operating mode (explore / plan / write_test / write_no_test). Read-only
    # modes are enforced by the ToolExecutor; the mode's prompt addendum is
    # appended to the system prompt by BaseAgent. Default preserves full
    # access.
    mode: AgentMode = AgentMode.WRITE_TEST
    # Context compaction (Phase D): shrink the conversation history with a
    # model summary (deterministic truncation fallback) once it crosses
    # compaction_threshold * the model's max_context_window, keeping the
    # last compaction_keep_recent messages verbatim. compaction_model_id
    # None = cheapest configured chat model.
    compaction_enabled: bool = True
    compaction_threshold: float = 0.8
    compaction_keep_recent: int = 6
    compaction_model_id: Optional[str] = None
    # Episodic memory (pipeline continuity): at run start the agent recalls
    # memories relevant to the goal from the harness memory system (when one
    # is plugged in) and injects a bounded "Relevant memory" block; at run
    # end it persists an outcome episode (success AND failure). Both are
    # fail-open — memory problems never break the agent run.
    memory_recall_enabled: bool = True
    memory_write_enabled: bool = True
    memory_recall_top_k: int = 5
    # Wall-clock budget for a run, in seconds. 0 = unlimited (the default),
    # mirroring max_token_budget. When the elapsed time crosses it the run
    # stops with stop_reason="max_time" and offers the user a Continue prompt
    # (same affordance as the step and token caps).
    max_time_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "agent_type": self.agent_type,
            "model_id": self.model_id,
            "max_steps": self.max_steps,
            "max_retries": self.max_retries,
            "max_token_budget": self.max_token_budget,
            "system_prompt": self.system_prompt,
            "tools": list(self.tools) if self.tools is not None else None,
            "enable_loop_detection": self.enable_loop_detection,
            "loop_threshold": self.loop_threshold,
            "auto_confirm_tools": self.auto_confirm_tools,
            "mode": self.mode.value,
            "compaction_enabled": self.compaction_enabled,
            "compaction_threshold": self.compaction_threshold,
            "compaction_keep_recent": self.compaction_keep_recent,
            "compaction_model_id": self.compaction_model_id,
            "memory_recall_enabled": self.memory_recall_enabled,
            "memory_write_enabled": self.memory_write_enabled,
            "memory_recall_top_k": self.memory_recall_top_k,
            "max_time_sec": self.max_time_sec,
        }

    @classmethod
    def from_dict(cls, d: dict) -> AgentConfig:
        return cls(
            agent_type=d.get("agent_type", "react"),
            model_id=d.get("model_id"),
            max_steps=d.get("max_steps", 10),
            max_retries=d.get("max_retries", 3),
            max_token_budget=d.get("max_token_budget", 0),
            system_prompt=d.get("system_prompt"),
            tools=d.get("tools"),
            enable_loop_detection=d.get("enable_loop_detection", True),
            loop_threshold=d.get("loop_threshold", 3),
            auto_confirm_tools=d.get("auto_confirm_tools", False),
            # Absent key keeps the safe full-access default; present-but-
            # unrecognized values fall back to EXPLORE via parse_mode.
            mode=parse_mode(d["mode"]) if d.get("mode") is not None else AgentMode.WRITE_TEST,
            compaction_enabled=d.get("compaction_enabled", True),
            compaction_threshold=d.get("compaction_threshold", 0.8),
            compaction_keep_recent=d.get("compaction_keep_recent", 6),
            compaction_model_id=d.get("compaction_model_id"),
            memory_recall_enabled=d.get("memory_recall_enabled", True),
            memory_write_enabled=d.get("memory_write_enabled", True),
            memory_recall_top_k=d.get("memory_recall_top_k", 5),
            max_time_sec=float(d.get("max_time_sec", 0.0)),
        )


@dataclass
class AgentRunResult:
    """Aggregated result from a complete agent run.

    Contains the final output, all steps, token usage, and cost.
    """

    agent_id: str = ""
    goal: str = ""
    output: str = ""
    status: AgentStatus = AgentStatus.IDLE
    steps: list[AgentStep] = field(default_factory=list)
    total_tokens: int = 0
    total_duration_ms: float = 0.0
    cost_usd: float = 0.0
    model_used: str = ""
    tool_calls_made: list[dict] = field(default_factory=list)
    state: Optional[AgentState] = None

    def to_dict(self) -> dict:
        return {
            "agent_id": self.agent_id,
            "goal": self.goal,
            "output": self.output,
            "status": self.status.value if isinstance(self.status, AgentStatus) else str(self.status),
            "steps": [s.to_dict() for s in self.steps],
            "total_tokens": self.total_tokens,
            "total_duration_ms": self.total_duration_ms,
            "cost_usd": self.cost_usd,
            "model_used": self.model_used,
            "tool_calls_made": list(self.tool_calls_made),
        }


# ================================================================
# Loop Detector
# ================================================================

class LoopDetector:
    """Detects circular reasoning (same action+input repeated).

    AC-3.12: Same action+input repeats N times → agent recognizes loop.
    """

    def __init__(self, threshold: int = 3):
        self.threshold = threshold
        self._history: list[tuple[str, str]] = []

    def observe(self, action: str, action_input: dict) -> bool:
        """Record an action and check if it's looping.

        Returns:
            True if a loop is detected (action repeated >= threshold times).
        """
        # Create a hashable signature
        try:
            sig_input = json.dumps(action_input, sort_keys=True)
        except (TypeError, ValueError):
            sig_input = str(action_input)
        signature = f"{action}::{sig_input}"

        self._history.append((action, signature))

        # Count consecutive identical signatures
        count = 0
        for _, sig in reversed(self._history):
            if sig == signature:
                count += 1
            else:
                break

        return count >= self.threshold

    def reset(self) -> None:
        """Clear history."""
        self._history.clear()
