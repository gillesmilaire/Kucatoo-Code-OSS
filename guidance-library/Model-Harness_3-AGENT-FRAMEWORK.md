# Model Harness — Phase 3: Agent Framework

> **PRD Series**: Model-Harness  
> **Phase**: 3 — Agent Framework  
> **Target Models**: GLM 5.2 (agent loop design), DeepSeek V4 Pro (planning & execution), Kimi 2.7 Code (integration)  
> **Status**: Draft v1.0  
> **Estimated Effort**: 3–4 sprints (6–8 weeks)  
> **Depends on**: Phase 2 (Tool System & Function Calling)

---

## 1. Executive Summary

### 1.1 Problem Statement

The harness can route queries and call tools, but lacks **autonomous reasoning**:

- No multi-turn planning: model can't decompose a complex task into steps
- No memory of past steps: each query is stateless
- No self-reflection: can't detect and correct its own mistakes
- No persistent goals: can't work toward objectives across multiple turns

### 1.2 Vision

An **Agent Framework** that enables autonomous, goal-directed AI agents with:

- **ReAct loop**: Reasoning → Acting → Observing → Reflecting
- **Planning**: Decompose goals into sub-tasks
- **State persistence**: Maintain agent state across turns
- **Self-correction**: Detect errors and retry with adjusted strategy
- **Multi-agent coordination**: Specialized sub-agents (Phase 6)

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Task completion rate | > 80% first-pass | E2E benchmarks |
| Average steps per task | < 5 for typical tasks | Agent execution log |
| Self-correction success | > 70% | Error → retry → success rate |
| Planning accuracy | > 85% steps stay on plan | Plan vs. execution trace |

---

## 2. Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    Agent Framework Core                   │
│  ┌───────────────────────────────────────────────────┐  │
│  │               Agent (Base Class)                   │  │
│  │  ┌──────────┐ ┌───────────┐ ┌────────────────┐   │  │
│  │  │ ReAct    │ │ Planning  │ │ State Manager  │   │  │
│  │  │ Loop     │ │ Engine    │ │                │   │  │
│  │  └──────────┘ └───────────┘ └────────────────┘   │  │
│  └───────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────┐  │
│  │         Agent Registry & Factory                   │  │
│  │  ┌──────────┐ ┌───────────┐ ┌────────────────┐   │  │
│  │  │ Agent    │ │ Agent     │ │ Agent          │   │  │
│  │  │ Type     │ │ Config    │ │ Lifecycle      │   │  │
│  │  │ Registry │ │ Loader    │ │ Manager        │   │  │
│  │  └──────────┘ └───────────┘ └────────────────┘   │  │
│  └───────────────────────────────────────────────────┘  │
├─────────────────────────────────────────────────────────┤
│              Phase 2: Tool System                         │
│  ┌──────────┐ ┌───────────┐ ┌────────────────────────┐  │
│  │ Tool     │ │ Tool      │ │ ToolCallHandler        │  │  │
│  │ Registry │ │ Executor  │ │ (injection)            │  │  │
│  └──────────┘ └───────────┘ └────────────────────────┘  │
├─────────────────────────────────────────────────────────┤
│              Phase 1: Provider Mesh                       │
├─────────────────────────────────────────────────────────┤
│              Phase 0: ModelHarness Core                   │
└─────────────────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 Agent Base Class

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import AsyncIterator, Optional, Any
import uuid
import json
from datetime import datetime

class AgentStatus(Enum):
    IDLE = "idle"
    THINKING = "thinking"
    ACTING = "acting"
    OBSERVING = "observing"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"

@dataclass
class AgentStep:
    """A single step in the agent's reasoning chain."""
    step_number: int
    thought: str = ""
    action: Optional[str] = None
    action_input: Optional[dict] = None
    observation: Optional[str] = None
    output: Optional[str] = None
    status: AgentStatus = AgentStatus.THINKING
    duration_ms: float = 0.0
    token_usage: dict = field(default_factory=dict)

@dataclass
class AgentState:
    """Persistent state for an agent run."""
    agent_id: str = field(default_factory=lambda: f"agent_{uuid.uuid4().hex[:8]}")
    goal: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    status: AgentStatus = AgentStatus.IDLE
    steps: list[AgentStep] = field(default_factory=list)
    plan: Optional[list[str]] = None
    context: dict = field(default_factory=dict)
    memory: list[dict] = field(default_factory=list)  # Phase 4 integration point

class BaseAgent(ABC):
    """Abstract base class for all agents."""

    def __init__(
        self,
        harness: "ModelHarness",
        tool_registry: "ToolRegistry",
        tool_executor: "ToolExecutor",
        system_prompt: Optional[str] = None,
        max_steps: int = 10,
        model_id: Optional[str] = None,
    ):
        self.harness = harness
        self.tools = tool_registry
        self.executor = tool_executor
        self.system_prompt = system_prompt or self._default_system_prompt()
        self.max_steps = max_steps
        self.model_id = model_id
        self.state: Optional[AgentState] = None

    @abstractmethod
    def _default_system_prompt(self) -> str:
        ...

    @abstractmethod
    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        """Execute the agent loop for a given goal."""
        ...

    async def _think(self, messages: list[dict], tools: list[dict]) -> str:
        """Send messages to the model and get a response."""
        response_chunks = []
        tool_calls = []

        async for chunk in self.harness.query(
            prompt="",
            model_id=self.model_id,
            tools=tools,
            messages=messages,
        ):
            response_chunks.append(chunk.content or "")
            if chunk.tool_calls:
                tool_calls.extend(chunk.tool_calls)

        full_response = "".join(response_chunks)

        if tool_calls:
            return json.dumps({
                "thought": full_response,
                "tool_calls": tool_calls,
            })
        return full_response

    def _build_messages(self) -> list[dict]:
        """Build the message array including system prompt, history, and current step."""
        messages = [{"role": "system", "content": self.system_prompt}]

        # Add relevant history from agent state
        for step in self.state.steps:
            if step.action:
                messages.append({
                    "role": "assistant",
                    "content": step.thought,
                    "tool_calls": self._format_tool_calls(step) if step.action else None,
                })
            if step.observation:
                messages.append({
                    "role": "tool",
                    "tool_call_id": f"call_{step.step_number}",
                    "content": step.observation,
                })

        return messages

    def _format_tool_calls(self, step: AgentStep) -> list[dict]:
        if not step.action:
            return []
        return [{
            "id": f"call_{step.step_number}",
            "type": "function",
            "function": {
                "name": step.action,
                "arguments": json.dumps(step.action_input or {}),
            },
        }]
```

### 3.2 ReAct Agent Implementation

```python
import json
import time

REACT_SYSTEM_PROMPT = """You are an autonomous agent that works through tasks step by step.

For each step, you will:
1. **THINK**: Analyze the current situation and decide what to do next
2. **ACT**: Use one of the available tools to make progress
3. **OBSERVE**: See the result of your action
4. **REPEAT**: Continue until the goal is achieved

CRITICAL RULES:
- Always think before acting
- Use tools to gather information, not to guess
- If a tool fails, try a different approach
- When the goal is complete, respond with: FINAL_ANSWER: [your final response]
- Do NOT claim to have done something you haven't verified with a tool
- If stuck after 3 attempts, explain what you know and what you're missing

Available tools: {tool_descriptions}
"""

class ReActAgent(BaseAgent):
    """Standard ReAct (Reasoning + Acting) agent."""

    def _default_system_prompt(self) -> str:
        return REACT_SYSTEM_PROMPT

    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        self.state = AgentState(goal=goal)
        self.model_id = kwargs.get("model_id", self.model_id)

        # Format system prompt with available tools
        tools = self.tools.openai_tools()
        tool_descriptions = "\n".join([
            f"  - {t['function']['name']}: {t['function']['description']}"
            for t in tools
        ])
        self.system_prompt = self._default_system_prompt().format(
            tool_descriptions=tool_descriptions
        )

        # Initial plan (first thinking step)
        yield AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nCreating plan...",
            status=AgentStatus.THINKING,
        )

        messages = [{"role": "user", "content": goal}]

        for step_num in range(1, self.max_steps + 1):
            step_start = time.time()
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)

            try:
                # === THINK ===
                response = await self._think(messages, tools)

                # Parse response
                try:
                    parsed = json.loads(response)
                    thought = parsed.get("thought", "")
                    tool_calls = parsed.get("tool_calls", [])
                except json.JSONDecodeError:
                    thought = response
                    tool_calls = []

                step.thought = thought

                # Check for final answer
                if "FINAL_ANSWER:" in thought:
                    final = thought.split("FINAL_ANSWER:")[-1].strip()
                    step.output = final
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.steps.append(step)
                    self.state.status = AgentStatus.COMPLETED
                    yield step
                    return

                if not tool_calls:
                    # Model didn't use tools — might be confused
                    step.observation = "No tool was called. Remember to use available tools."
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.steps.append(step)
                    yield step
                    continue

                # === ACT ===
                for tc in tool_calls:
                    step.status = AgentStatus.ACTING
                    step.action = tc["function"]["name"]
                    try:
                        step.action_input = json.loads(tc["function"]["arguments"])
                    except json.JSONDecodeError:
                        step.action_input = {}

                    yield step

                    # === OBSERVE ===
                    step.status = AgentStatus.OBSERVING

                    # Execute tool
                    result = await self.executor.execute(
                        self.tools.get(step.action),
                        step.action_input,
                    )

                    step.observation = json.dumps(result, ensure_ascii=False)

                    # Add to messages for next iteration
                    messages.append({
                        "role": "assistant",
                        "content": thought,
                        "tool_calls": self._format_tool_calls(step),
                    })
                    messages.append({
                        "role": "tool",
                        "tool_call_id": f"call_{step_num}",
                        "content": step.observation,
                    })

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.steps.append(step)
                yield step

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.observation = f"Error: {type(e).__name__}: {str(e)}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.steps.append(step)
                self.state.status = AgentStatus.FAILED
                yield step

                # If still within limit, let agent retry
                if step_num < self.max_steps:
                    messages.append({
                        "role": "user",
                        "content": f"The previous step failed: {step.observation}\nPlease try a different approach."
                    })
                    continue
                break

        # If we exhaust max_steps without completion
        self.state.status = AgentStatus.COMPLETED if self.state.steps[-1].status == AgentStatus.COMPLETED else AgentStatus.FAILED
        if self.state.status != AgentStatus.COMPLETED:
            yield AgentStep(
                step_number=self.max_steps + 1,
                thought=f"Reached maximum steps ({self.max_steps}) without completing goal: {goal}",
                status=AgentStatus.FAILED,
                output=f"I was unable to complete the task within {self.max_steps} steps. "
                       f"Completed {len(self.state.steps)} steps. "
                       f"Last status: {self.state.steps[-1].status.value if self.state.steps else 'none'}",
            )
```

### 3.3 Planning Agent

```python
PLANNER_SYSTEM_PROMPT = """You are a planning agent. Your job is to decompose complex goals into executable step-by-step plans.

For each step in the plan, specify:
1. What action to take
2. Which tool to use (if any)
3. What information you expect to gain

Format your response as a JSON array of steps:
[
    {"step": 1, "action": "description", "tool": "tool_name", "expected_outcome": "..."},
    {"step": 2, ...}
]

Available tools: {tool_descriptions}
"""

class PlanningAgent(BaseAgent):
    """Agent that creates and follows structured plans."""

    def _default_system_prompt(self) -> str:
        return PLANNER_SYSTEM_PROMPT

    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        self.state = AgentState(goal=goal)
        tools = self.tools.openai_tools()

        # Phase 1: Plan
        yield AgentStep(
            step_number=0,
            thought=f"Creating plan for: {goal}",
            status=AgentStatus.THINKING,
        )

        plan_response = await self._think(
            [{"role": "user", "content": f"Create a detailed step-by-step plan to: {goal}"}],
            tools=[],
        )

        try:
            plan = json.loads(plan_response)
            if isinstance(plan, list):
                self.state.plan = [step["action"] for step in plan]
            yield AgentStep(
                step_number=0,
                thought=f"Plan created with {len(self.state.plan)} steps:\n" +
                        "\n".join(f"  {i+1}. {s}" for i, s in enumerate(self.state.plan)),
                status=AgentStatus.COMPLETED,
                output=json.dumps(plan, indent=2),
            )
        except json.JSONDecodeError:
            self.state.plan = [plan_response]
            yield AgentStep(
                step_number=0,
                thought="Could not parse plan as JSON. Using raw response.",
                status=AgentStatus.COMPLETED,
                output=plan_response,
            )

        # Phase 2: Execute plan using ReAct for each step
        executor = ReActAgent(
            harness=self.harness,
            tool_registry=self.tools,
            tool_executor=self.executor,
            max_steps=5,
            model_id=self.model_id,
        )

        for i, step_goal in enumerate(self.state.plan):
            yield AgentStep(
                step_number=i + 1,
                thought=f"Executing plan step {i+1}: {step_goal}",
                status=AgentStatus.THINKING,
            )

            async for sub_step in executor.run(step_goal):
                sub_step.step_number = i + 1  # Keep plan step numbering
                yield sub_step

    async def _think(self, messages: list[dict], tools: list[dict]) -> str:
        """Override to use non-streaming for plan generation."""
        response_chunks = []
        async for chunk in self.harness.query(
            prompt="",
            model_id=self.model_id,
            tools=tools or None,
            messages=messages,
        ):
            if chunk.content:
                response_chunks.append(chunk.content)
        return "".join(response_chunks)
```

### 3.4 Reflection & Self-Correction

```python
REFLECTION_PROMPT = """You are an AI agent that has just completed a step. Analyze the result and decide what to do next.

Previous goal: {goal}
Current step: {step_number}
Action taken: {action}
Result: {observation}

Reflect on:
1. Did the action succeed? If not, why?
2. Are we making progress toward the goal?
3. Should we continue with the current plan or change approach?
4. Is there a simpler or more direct path?

Output your analysis as JSON:
{{
    "assessment": "success|partial|failure",
    "reasoning": "explanation of assessment",
    "next_action": "continue|retry|change_plan|complete",
    "revised_approach": "description of what to do next, if changing plan"
}}
"""

class ReflectiveAgent(ReActAgent):
    """ReAct agent with self-reflection after each step."""

    async def run(self, goal: str, **kwargs) -> AsyncIterator[AgentStep]:
        self.state = AgentState(goal=goal)
        self.model_id = kwargs.get("model_id", self.model_id)

        yield AgentStep(
            step_number=0,
            thought=f"Goal: {goal}\nStarting reflective execution...",
            status=AgentStatus.THINKING,
        )

        messages = [{"role": "user", "content": goal}]
        retry_count = 0
        max_retries = 3

        for step_num in range(1, self.max_steps + 1):
            step = AgentStep(step_number=step_num, status=AgentStatus.THINKING)
            step_start = time.time()

            try:
                # THINK
                response = await self._think(messages, self.tools.openai_tools())
                try:
                    parsed = json.loads(response)
                    thought = parsed.get("thought", "")
                    tool_calls = parsed.get("tool_calls", [])
                except json.JSONDecodeError:
                    thought = response
                    tool_calls = []

                step.thought = thought

                if "FINAL_ANSWER:" in thought:
                    step.output = thought.split("FINAL_ANSWER:")[-1].strip()
                    step.status = AgentStatus.COMPLETED
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.steps.append(step)
                    self.state.status = AgentStatus.COMPLETED
                    yield step
                    return

                if not tool_calls:
                    step.observation = "No tool called. Trying again with explicit instruction."
                    step.status = AgentStatus.OBSERVING
                    step.duration_ms = (time.time() - step_start) * 1000
                    self.state.steps.append(step)
                    yield step
                    messages.append({
                        "role": "user",
                        "content": "You didn't use any tools. Please use the available tools to make progress."
                    })
                    continue

                # ACT + OBSERVE
                for tc in tool_calls[:1]:  # One action at a time for reflection
                    step.action = tc["function"]["name"]
                    step.action_input = json.loads(tc["function"]["arguments"])
                    step.status = AgentStatus.ACTING
                    yield step

                    result = await self.executor.execute(
                        self.tools.get(step.action), step.action_input
                    )
                    step.observation = json.dumps(result, ensure_ascii=False)
                    step.status = AgentStatus.OBSERVING

                # === REFLECT ===
                reflection_msg = REFLECTION_PROMPT.format(
                    goal=goal,
                    step_number=step_num,
                    action=step.action,
                    observation=step.observation,
                )

                reflection_response = await self._think(
                    [{"role": "user", "content": reflection_msg}],
                    tools=[],
                )

                try:
                    reflection = json.loads(reflection_response)
                except json.JSONDecodeError:
                    reflection = {"assessment": "unknown", "next_action": "continue"}

                step.thought += f"\n\n[Reflection: {reflection.get('assessment', 'unknown')}]"
                step.thought += f"\n[Reasoning: {reflection.get('reasoning', '')}]"

                # Handle retries
                if reflection.get("assessment") == "failure":
                    retry_count += 1
                    if retry_count >= max_retries:
                        step.status = AgentStatus.FAILED
                        step.output = f"Failed after {retry_count} retries. Last error: {step.observation}"
                        self.state.status = AgentStatus.FAILED
                        step.duration_ms = (time.time() - step_start) * 1000
                        self.state.steps.append(step)
                        yield step
                        return
                    step.thought += f"\n[Retry {retry_count}/{max_retries}]"

                step.duration_ms = (time.time() - step_start) * 1000
                self.state.steps.append(step)
                yield step

                # Add to messages
                messages.append({
                    "role": "assistant",
                    "content": step.thought,
                    "tool_calls": self._format_tool_calls(step),
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": f"call_{step_num}",
                    "content": step.observation,
                })

                if reflection.get("next_action") == "complete":
                    step.status = AgentStatus.COMPLETED
                    step.output = f"Goal achieved in {step_num} steps"
                    self.state.status = AgentStatus.COMPLETED
                    return

                if reflection.get("next_action") == "change_plan":
                    messages.append({
                        "role": "user",
                        "content": f"Change of plan: {reflection.get('revised_approach', 'Continue with adjusted strategy.')}"
                    })

            except Exception as e:
                step.status = AgentStatus.FAILED
                step.observation = f"Error: {e}"
                step.duration_ms = (time.time() - step_start) * 1000
                self.state.steps.append(step)
                yield step
```

### 3.5 Agent Registry & Factory

```python
class AgentRegistry:
    """Registry of available agent types."""

    def __init__(self):
        self._agents: dict[str, type[BaseAgent]] = {}

    def register(self, name: str, agent_class: type[BaseAgent]):
        self._agents[name] = agent_class

    def create(
        self,
        agent_type: str,
        harness: "ModelHarness",
        tool_registry: "ToolRegistry",
        tool_executor: "ToolExecutor",
        **kwargs,
    ) -> BaseAgent:
        if agent_type not in self._agents:
            raise KeyError(f"Unknown agent type: '{agent_type}'. Available: {list(self._agents.keys())}")
        agent_class = self._agents[agent_type]
        return agent_class(
            harness=harness,
            tool_registry=tool_registry,
            tool_executor=tool_executor,
            **kwargs,
        )

# Register built-in agent types
registry = AgentRegistry()
registry.register("react", ReActAgent)
registry.register("planner", PlanningAgent)
registry.register("reflective", ReflectiveAgent)
```

---

## 4. Agent Configuration

### 4.1 YAML Configuration

```yaml
# agent-config.yaml
agents:
  default_agent: "reflective"
  
  react:
    type: "react"
    system_prompt: "Custom ReAct prompt..."
    max_steps: 15
    model_id: "deepseek-v4-pro"
    tools: ["read_file", "write_file", "list_files", "execute_python"]
  
  planner:
    type: "planner"
    max_steps: 20
    model_id: "GLM-5.2"
    plan_model: "deepseek-v4-pro"  # Different model for planning vs execution
  
  reflective:
    type: "reflective"
    max_steps: 10
    max_retries: 3
    model_id: "deepseek-v4-pro"
  
  coding_agent:
    type: "reflective"
    model_id: "deepseek-v4-pro"
    tools: ["read_file", "write_file", "execute_python", "web_search"]
    max_steps: 25
    system_prompt: |
      You are a coding assistant agent. Follow these steps for each task:
      1. Understand the requirements
      2. Plan the implementation
      3. Write the code
      4. Test the code
      5. Fix any issues
```

### 4.2 API Endpoint

```python
# Flask route for agent execution
@app.route("/api/agent/run", methods=["POST"])
async def agent_run():
    data = request.json
    goal = data.get("goal")
    agent_type = data.get("agent_type", "reflective")
    model_id = data.get("model_id")
    stream = data.get("stream", True)

    agent = agent_registry.create(
        agent_type=agent_type,
        harness=harness,
        tool_registry=tool_registry,
        tool_executor=tool_executor,
        model_id=model_id,
    )

    def generate():
        async for step in agent.run(goal):
            yield f"data: {json.dumps(step.__dict__, default=str)}\n\n"
        yield "data: [DONE]\n\n"

    return Response(generate(), mimetype="text/event-stream")
```

---

## 5. Implementation Plan

### Sprint 1: Agent Core (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `BaseAgent` ABC + data models | TL | 4 | Base class |
| `AgentState` + persistence | Dev | 4 | State management |
| Message builder (system + history) | Dev | 3 | Context assembly |
| `ReActAgent` implementation | Dev | 8 | Core loop |
| Unit tests for basic loop | Dev | 5 | Test suite |

### Sprint 2: Advanced Agents (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `PlanningAgent` with plan/execute split | Dev | 8 | Planner agent |
| `ReflectiveAgent` with self-correction | Dev | 8 | Reflection loop |
| `AgentRegistry` + factory | Dev | 3 | Agent creation |
| Tool call formatting for agent loop | Dev | 4 | Integration with Phase 2 |
| `FINAL_ANSWER` detection | Dev | 2 | Completion detection |

### Sprint 3: Integration & Testing (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Flask endpoint (`/api/agent/run`) | Dev | 4 | REST API |
| Agent config YAML loader | Dev | 3 | Configuration |
| E2E tests: file-writing agent | Dev | 6 | Integration tests |
| E2E tests: coding agent | Dev | 6 | Integration tests |
| Error recovery: token limits, timeouts | Dev | 4 | Resilience |
| Documentation + agent development guide | TL | 4 | Docs |

### Sprint 4: Hardening & Benchmarks (Weeks 7–8)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Benchmark suite (10 standard tasks) | Dev | 6 | Performance baseline |
| Agent timeout handling | Dev | 3 | Graceful degradation |
| Step-level token tracking | Dev | 3 | Cost attribution |
| Circular reasoning detection | Dev | 4 | Loop breaker |
| Agent state serialization/restore | Dev | 5 | Pause/resume |

---

## 6. Benchmarks

### 6.1 Standard Task Suite

| Task | Complexity | Expected Steps | Models Tested |
|------|-----------|---------------|--------------|
| Read file and summarize | Simple | 2–3 | GLM, DeepSeek, Kimi |
| Write code from spec | Medium | 5–10 | DeepSeek, GLM |
| Multi-file refactor | Complex | 8–15 | DeepSeek |
| Research + write report | Complex | 10–20 | GLM, DeepSeek |
| Debug failing code | Medium | 3–8 | DeepSeek, Kimi |

### 6.2 Agent Comparison

| Agent Type | Simple Tasks | Medium Tasks | Complex Tasks | Self-Correction |
|-----------|-------------|-------------|--------------|-----------------|
| ReAct | 85% | 65% | 40% | None |
| Planner+ReAct | 80% | 70% | 55% | Minimal |
| Reflective | 82% | 72% | 58% | Good (70% recovery) |

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| Agent enters infinite loop | Medium | High | Max steps limit; loop detection (same action+result > 3×) |
| Token usage spikes | Medium | Medium | Per-step token budget; truncate history |
| Model refuses to use tools | Medium | Medium | Strong system prompt; fallback to direct instruction |
| Reflection overhead slows execution | Low | Medium | Configurable; skip reflection for simple tasks |
| Agent state data loss | Low | High | Periodic serialization; crash recovery |

---

## 8. Acceptance Criteria

### ReAct Loop Correctness
- [ ] **AC-3.1**: Agent given goal "Find the weather in Paris" with a `get_weather` tool: executes THINK → ACT (call get_weather) → OBSERVE (result) → COMPLETED, total steps ≤ 3
- [ ] **AC-3.2**: Agent given goal without available tools: responds with FINAL_ANSWER explaining it cannot complete the task, does not hallucinate tool calls
- [ ] **AC-3.3**: Agent goal "Calculate (10 + 5) * 3" with a `calculator` tool: calls calculator with correct expression, returns correct result of 45
- [ ] **AC-3.4**: Agent hits `max_steps=3` without completing goal → returns `AgentStatus.FAILED` with reason "Max steps exceeded" and partial results in state.steps

### Planning Engine
- [ ] **AC-3.5**: Planner+ReAct agent given "Write and test a function that returns Fibonacci numbers": first step generates plan with ≥ 3 sub-tasks (write, test, verify), all plan steps executed
- [ ] **AC-3.6**: Plan step fails → agent replans remaining steps (original plan preserved in state.plan for audit)
- [ ] **AC-3.7**: Plan accuracy ≥ 85%: actual execution trace steps match planned steps (measured across 20 benchmark tasks)

### State Persistence
- [ ] **AC-3.8**: `AgentState` serializes to JSON and back without data loss (all fields including datetime, steps, context, memory)
- [ ] **AC-3.9**: Agent paused mid-execution → state saved → loaded in new process → agent resumes from last completed step
- [ ] **AC-3.10**: Corrupted state file → agent detects, logs error, starts fresh rather than crashing

### Self-Correction (Reflective Agent)
- [ ] **AC-3.11**: Tool returns error → Reflective agent retries with different arguments (not identical call), success rate ≥ 70% across 20 induced-error scenarios
- [ ] **AC-3.12**: Loop detection: same action+input repeats 3 times → agent recognizes loop, logs warning, tries alternative approach
- [ ] **AC-3.13**: Agent generates invalid JSON for tool call → self-corrects by re-parsing or regenerating without external intervention

### Agent Lifecycle
- [ ] **AC-3.14**: `BaseAgent.run(goal)` yields `AsyncIterator[AgentStep]` — consumer receives each step as it completes (streaming)
- [ ] **AC-3.15**: Agent status transitions follow valid state machine: IDLE → THINKING → ACTING → OBSERVING → (THINKING | COMPLETED | FAILED)
- [ ] **AC-3.16**: `AgentRegistry.get("reflective")` returns ReflectiveAgent factory; `AgentRegistry.list_types()` returns all registered agent types

### Safety & Budget
- [ ] **AC-3.17**: Agent with `max_token_budget=5000` stops after cumulative token usage exceeds budget (measured via API response usage fields), returns status with budget_exceeded=True
- [ ] **AC-3.18**: `requires_confirmation` tool call within agent → agent pauses, emits `AgentStatus.PAUSED`, resumes only after external signal
- [ ] **AC-3.19**: Cost per agent run is tracked and logged: `agent_run_cost = sum(step.token_usage.total_tokens * model_cost_per_token)`

### Integration Handoff
- [ ] **AC-3.20**: Agent uses Phase 2 `ToolRegistry` and `ToolExecutor` via constructor injection — no hard dependency, mockable for unit tests
- [ ] **AC-3.21**: Agent writes to Phase 4 `MemoryManager` interface (memory.write()) when memory_manager is injected; gracefully degrades when None

---

*End of Phase 3 PRD. Next: Phase 4 — Memory Systems (STM/MTM/LTM).*
