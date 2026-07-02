"""
H3: Agent Framework — ReAct reasoning loop, planning, state persistence, self-correction.

Enables autonomous, goal-directed AI agents with:
- ReAct loop: Reason → Act → Observe → Reflect
- Plan-and-Solve: Decompose goals into sub-tasks
- State management: Persist agent state across turns
- Self-correction: Detect errors, retry with adjusted strategy
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from enum import Enum
from typing import AsyncIterator, Optional

from model_harness.core.interfaces import (
    IAgentFramework,
    IProviderMesh,
    IToolSystem,
    IMemorySystems,
    QueryRequest,
    Message,
    MessageRole,
    AgentStep,
    AgentResult,
)

logger = logging.getLogger(__name__)


class AgentStatus(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"
    ACTING = "acting"
    OBSERVING = "observing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentStrategy(str, Enum):
    REACT = "react"
    PLAN_AND_SOLVE = "plan_and_solve"
    CHAIN_OF_THOUGHT = "cot"


# ─── Agent Implementation ──────────────────────────────────────

class ReActFramework(IAgentFramework):
    """
    ReAct-based agent framework (H3).

    Implements the Reason → Act → Observe → Reflect loop
    with tool calling via the ToolSystem and model queries
    via the ProviderMesh.

    The agent:
    1. Receives a goal
    2. Plans an approach (optional planning step)
    3. Enters the ReAct loop:
       - Reason: Think about what to do next
       - Act: Call a tool or formulate a response
       - Observe: Process the tool result
       - Reflect: Decide whether to continue or finish
    4. Returns the final answer
    """

    def __init__(
        self,
        provider_mesh: IProviderMesh,
        tool_system: IToolSystem,
        memory_systems: IMemorySystems | None = None,
        *,
        default_strategy: AgentStrategy = AgentStrategy.REACT,
        max_steps: int = 15,
        max_retries: int = 3,
        enable_self_correction: bool = True,
        enable_planning: bool = True,
    ):
        self._provider_mesh = provider_mesh
        self._tool_system = tool_system
        self._memory_systems = memory_systems
        self._default_strategy = default_strategy
        self._max_steps = max_steps
        self._max_retries = max_retries
        self._enable_self_correction = enable_self_correction
        self._enable_planning = enable_planning

        # Active agent sessions
        self._sessions: dict[str, dict] = {}
        self._cancel_flags: dict[str, bool] = {}

    # ─── Main Entry Points ─────────────────────────────────────

    async def run(
        self,
        goal: str,
        *,
        tools: list[str] | None = None,
        max_steps: int | None = None,
        session_id: str | None = None,
        strategy: AgentStrategy | None = None,
    ) -> AgentResult:
        """
        Run an agent to achieve a goal.

        Args:
            goal: The objective to accomplish
            tools: Tool tags to make available
            max_steps: Override default max steps
            session_id: Session identifier for memory
            strategy: Override default reasoning strategy

        Returns:
            AgentResult with the final answer and execution trace
        """
        session_id = session_id or f"agent_{uuid.uuid4().hex[:12]}"
        max_steps = max_steps or self._max_steps
        strategy = strategy or self._default_strategy

        logger.info("Agent [%s] starting | goal='%s' | strategy=%s", session_id, goal[:80], strategy)

        # Initialize session
        self._sessions[session_id] = {
            "goal": goal,
            "status": AgentStatus.THINKING,
            "steps": [],
            "messages": [
                Message(role=MessageRole.SYSTEM, content=self._build_system_prompt(tools)),
                Message(role=MessageRole.USER, content=goal),
            ],
            "tokens_used": 0,
            "cost_usd": 0.0,
            "started_at": datetime.now(),
        }
        self._cancel_flags[session_id] = False

        try:
            if strategy == AgentStrategy.PLAN_AND_SOLVE and self._enable_planning:
                await self._plan_phase(session_id, goal, tools)

            result = await self._react_loop(session_id, tools, max_steps)

            self._sessions[session_id]["status"] = AgentStatus.COMPLETED
            return result

        except asyncio.CancelledError:
            self._sessions[session_id]["status"] = AgentStatus.CANCELLED
            return AgentResult(
                success=False,
                answer="Agent was cancelled.",
                steps=[AgentStep(step_number=0, thought="Cancelled", status="cancelled")],
                total_steps=0,
                tokens_used=0,
                cost_usd=0.0,
                session_id=session_id,
            )
        except Exception as e:
            logger.exception("Agent [%s] failed: %s", session_id, e)
            self._sessions[session_id]["status"] = AgentStatus.FAILED
            return AgentResult(
                success=False,
                answer=f"Agent failed: {str(e)}",
                steps=[],
                total_steps=0,
                tokens_used=0,
                cost_usd=0.0,
                session_id=session_id,
            )

    async def run_stream(
        self,
        goal: str,
        *,
        tools: list[str] | None = None,
        max_steps: int | None = None,
        session_id: str | None = None,
    ) -> AsyncIterator[AgentStep]:
        """
        Run an agent with streaming step updates.

        Yields an AgentStep after each reasoning cycle.
        """
        session_id = session_id or f"agent_{uuid.uuid4().hex[:12]}"
        max_steps = max_steps or self._max_steps

        self._sessions[session_id] = {
            "goal": goal,
            "status": AgentStatus.THINKING,
            "steps": [],
            "messages": [
                Message(role=MessageRole.SYSTEM, content=self._build_system_prompt(tools)),
                Message(role=MessageRole.USER, content=goal),
            ],
            "tokens_used": 0,
            "cost_usd": 0.0,
        }
        self._cancel_flags[session_id] = False

        step_num = 0
        while step_num < max_steps:
            if self._cancel_flags.get(session_id, False):
                yield AgentStep(
                    step_number=step_num,
                    thought="Agent cancelled by user.",
                    status="cancelled",
                )
                return

            step = await self._execute_one_step(session_id, tools, step_num + 1)
            yield step

            if step.status in ("completed", "failed"):
                return

            step_num += 1

    # ─── Core ReAct Loop ───────────────────────────────────────

    async def _react_loop(
        self, session_id: str, tools: list[str] | None, max_steps: int
    ) -> AgentResult:
        """Execute the main ReAct reasoning loop."""
        session = self._sessions[session_id]
        steps: list[AgentStep] = []
        total_tokens = 0
        total_cost = 0.0

        for step_num in range(1, max_steps + 1):
            if self._cancel_flags.get(session_id, False):
                return AgentResult(
                    success=False,
                    answer="Agent cancelled by user.",
                    steps=steps,
                    total_steps=step_num - 1,
                    tokens_used=total_tokens,
                    cost_usd=total_cost,
                    session_id=session_id,
                )

            step = await self._execute_one_step(session_id, tools, step_num)
            steps.append(step)
            total_tokens += getattr(step, "tokens_used", 0)

            if step.status == "completed":
                return AgentResult(
                    success=True,
                    answer=step.observation or step.thought,
                    steps=steps,
                    total_steps=step_num,
                    tokens_used=total_tokens,
                    cost_usd=total_cost,
                    session_id=session_id,
                )
            elif step.status == "failed":
                return AgentResult(
                    success=False,
                    answer=step.observation or "Agent failed to complete the task.",
                    steps=steps,
                    total_steps=step_num,
                    tokens_used=total_tokens,
                    cost_usd=total_cost,
                    session_id=session_id,
                )

        # Max steps reached
        return AgentResult(
            success=False,
            answer=f"Agent reached maximum steps ({max_steps}) without completing the task.",
            steps=steps,
            total_steps=max_steps,
            tokens_used=total_tokens,
            cost_usd=total_cost,
            session_id=session_id,
        )

    async def _execute_one_step(
        self, session_id: str, tools: list[str] | None, step_num: int
    ) -> AgentStep:
        """Execute a single ReAct cycle: Reason → Act → Observe."""
        session = self._sessions[session_id]

        # 1. REASON: Call the model with conversation history + available tools
        openai_tools = self._tool_system.get_openai_tools(tags=tools) if tools else None

        request = QueryRequest(
            messages=list(session["messages"]),
            tools=openai_tools,
            temperature=0.7,
        )

        try:
            response = await self._provider_mesh.query(request)
        except Exception as e:
            return AgentStep(
                step_number=step_num,
                thought=f"Model call failed: {str(e)}",
                status="failed",
            )

        response_msg = response.message
        session["messages"].append(response_msg)
        session["tokens_used"] += response.tokens_used
        session["cost_usd"] += response.cost_usd

        # 2. ACT: Check if the model wants to call a tool
        if response_msg.tool_calls:
            tool_call = response_msg.tool_calls[0]
            tool_name = tool_call["function"]["name"]
            tool_args = __import__("json").loads(tool_call["function"]["arguments"])

            step = AgentStep(
                step_number=step_num,
                thought=response_msg.content or f"Calling tool: {tool_name}",
                action=tool_name,
                action_input=tool_args,
                status="acting",
            )

            # 3. OBSERVE: Execute the tool
            try:
                result = await self._tool_system.execute(tool_name, tool_args)
                if result["success"]:
                    observation = str(result["result"])
                else:
                    observation = f"Error: {result['error']}"
                    if self._enable_self_correction:
                        observation += "\n\nPlease try an alternative approach."
            except Exception as e:
                observation = f"Tool execution error: {str(e)}"

            step.observation = observation

            # Inject tool result back into conversation
            session["messages"].append(Message(
                role=MessageRole.TOOL,
                content=observation,
                tool_call_id=tool_call.get("id", ""),
            ))

            # Check if this was the final answer tool
            if tool_name in ("finish", "final_answer", "complete"):
                step.status = "completed"

            return step

        else:
            # No tool call — this is the final answer
            return AgentStep(
                step_number=step_num,
                thought=response_msg.content,
                observation=response_msg.content,
                status="completed",
            )

    # ─── Planning Phase ────────────────────────────────────────

    async def _plan_phase(
        self, session_id: str, goal: str, tools: list[str] | None
    ) -> None:
        """Generate a plan before starting the ReAct loop."""
        planning_prompt = Message(
            role=MessageRole.USER,
            content=(
                f"Before executing the goal, create a step-by-step plan.\n\n"
                f"Goal: {goal}\n\n"
                f"Break this down into 3-7 clear steps. "
                f"For each step, specify what action to take and what tool (if any) to use.\n\n"
                f"Respond with a numbered list of steps only."
            ),
        )

        session = self._sessions[session_id]
        session["messages"].append(planning_prompt)

        request = QueryRequest(
            messages=list(session["messages"]),
            temperature=0.3,  # Lower temperature for planning
        )

        try:
            response = await self._provider_mesh.query(request)
            plan = response.message.content
            session["messages"].append(response.message)
            session["messages"].append(Message(
                role=MessageRole.SYSTEM,
                content=f"Here is the plan to follow:\n{plan}",
            ))
            session["tokens_used"] += response.tokens_used
            session["cost_usd"] += response.cost_usd

            logger.info("Agent [%s] plan generated:\n%s", session_id, plan)

        except Exception as e:
            logger.warning("Agent [%s] planning failed: %s", session_id, e)

    # ─── Helpers ───────────────────────────────────────────────

    def _build_system_prompt(self, tools: list[str] | None) -> str:
        """Build the agent's system prompt."""
        available_tools = self._tool_system.list_tools(tags=tools) if tools else self._tool_system.list_tools()
        tool_descriptions = "\n".join(
            f"- **{t['name']}**: {t['description']}"
            for t in available_tools
        )

        return (
            "You are an autonomous AI agent with access to tools.\n\n"
            "## Your Process\n"
            "1. **Analyze** the user's goal carefully.\n"
            "2. **Plan** the steps needed to achieve it.\n"
            "3. **Execute** by calling the appropriate tools.\n"
            "4. **Observe** the results and adjust if needed.\n"
            "5. **Complete** when the goal is achieved.\n\n"
            "## Available Tools\n"
            f"{tool_descriptions}\n\n"
            "## Rules\n"
            "- Call tools using their exact names with the required parameters.\n"
            "- If a tool fails, try a different approach.\n"
            "- Only provide your final answer when the task is truly complete.\n"
            "- Be thorough and accurate."
        )

    # ─── Session Management ────────────────────────────────────

    def get_agent_state(self, session_id: str) -> Optional[dict]:
        """Get current state of an agent session."""
        session = self._sessions.get(session_id)
        if not session:
            return None
        return {
            "session_id": session_id,
            "goal": session["goal"],
            "status": session["status"].value if isinstance(session["status"], AgentStatus) else session["status"],
            "steps_completed": len(session["steps"]),
            "tokens_used": session["tokens_used"],
            "cost_usd": session["cost_usd"],
            "messages_count": len(session["messages"]),
        }

    async def cancel(self, session_id: str) -> bool:
        """Cancel a running agent."""
        if session_id in self._sessions:
            self._cancel_flags[session_id] = True
            logger.info("Agent [%s] cancellation requested", session_id)
            return True
        return False

    def list_active_sessions(self) -> list[str]:
        """List all active agent session IDs."""
        return [
            sid for sid, s in self._sessions.items()
            if s["status"] not in (AgentStatus.COMPLETED, AgentStatus.FAILED, AgentStatus.CANCELLED)
        ]

    @property
    def stats(self) -> dict:
        """Get agent framework statistics."""
        active = self.list_active_sessions()
        return {
            "active_sessions": len(active),
            "total_sessions": len(self._sessions),
            "strategy": self._default_strategy.value,
            "max_steps": self._max_steps,
            "self_correction_enabled": self._enable_self_correction,
            "planning_enabled": self._enable_planning,
        }
