"""
Example: Complete Model Harness application demonstrating plug-and-play architecture.

This file shows:
1. Quick-start with pre-configured factories
2. Manual composition with custom modules
3. Tool registration
4. Agent-based queries
5. MCP server connection
6. Workflow definition and execution
7. Streaming queries

Run:
    python examples/full_demo.py
"""

import asyncio
import logging
import os
import sys

# Add parent directory to path for direct execution
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.core.config import HarnessConfig, ProviderConfig
from model_harness.core.interfaces import (
    Message, MessageRole, WorkflowDefinition, WorkflowStep, StepType,
    MCPConnection, MCPTransport,
)
from model_harness.factory import (
    create_minimal_harness,
    create_agent_harness,
    create_full_harness,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("demo")


# ─── Demo 1: Minimal Harness ──────────────────────────────────

async def demo_minimal():
    """Quick-start: direct model calls with routing."""
    print("\n" + "=" * 60)
    print("DEMO 1: Minimal Harness — Direct Query")
    print("=" * 60)

    harness = create_minimal_harness(
        models=[
            ProviderConfig(
                model_id="kimi-k2.7-highspeed",
                provider="kimi",
                api_base="https://api.moonshot.cn/v1",
                api_key_env="KIMI_API_KEY",
                cost_per_1k_input=0.0005,
                cost_per_1k_output=0.001,
            ),
        ],
    )

    # Show capabilities
    print(f"Capabilities: {harness.capabilities}")

    try:
        response = await harness.query(
            "Explain what Model Context Protocol (MCP) is in 2 sentences.",
            session_id="demo_session_1",
        )
        print(f"\nModel: {response.model_used}")
        print(f"Response: {response.message.content[:300]}...")
        print(f"Tokens: {response.tokens_used} | Cost: ${response.cost_usd:.6f}")
        print(f"Latency: {response.latency_ms:.0f}ms")
    except Exception as e:
        print(f"Query failed (expected if no API key): {e}")

    await harness.shutdown()


# ─── Demo 2: Tool Registration ────────────────────────────────

async def demo_tools():
    """Register and use custom tools."""
    print("\n" + "=" * 60)
    print("DEMO 2: Tool Registration")
    print("=" * 60)

    from model_harness.tool_system import ToolSystem

    tool_system = ToolSystem(sandbox_enabled=True)

    # Register a simple tool
    @tool_system.register_tool(tags=["utility"])
    def calculate(expression: str) -> str:
        """Evaluate a mathematical expression and return the result."""
        try:
            # Safe eval with limited builtins
            result = eval(
                expression,
                {"__builtins__": {}},
                {
                    "abs": abs, "round": round, "min": min, "max": max,
                    "sum": sum, "pow": pow, "int": int, "float": float,
                    "len": len, "range": range,
                },
            )
            return f"Result: {result}"
        except Exception as e:
            return f"Error evaluating expression: {e}"

    # Register a file-system tool
    @tool_system.register_tool(tags=["file"], requires_confirmation=True)
    def read_file(path: str) -> str:
        """Read the contents of a file."""
        try:
            with open(path) as f:
                content = f.read()
            return content if len(content) < 5000 else content[:5000] + "\n... (truncated)"
        except FileNotFoundError:
            return f"File not found: {path}"

    # List registered tools
    tools = tool_system.list_tools()
    print(f"Registered tools: {len(tools)}")
    for t in tools:
        print(f"  - {t['name']} (tags: {t['tags']}, confirm: {t['requires_confirmation']})")

    # Execute a tool
    result = await tool_system.execute("calculate", {"expression": "2 ** 10 + 5"})
    print(f"\nTool execution result: {result}")

    # Get OpenAI-formatted tools
    openai_tools = tool_system.get_openai_tools(tags=["utility"])
    print(f"\nOpenAI tool schemas: {len(openai_tools)} generated")


# ─── Demo 3: Agent Framework ──────────────────────────────────

async def demo_agent():
    """Full agent with tools."""
    print("\n" + "=" * 60)
    print("DEMO 3: Agent Framework — Multi-Step Reasoning")
    print("=" * 60)

    from model_harness.provider_mesh import ProviderMesh, RoutingStrategy
    from model_harness.tool_system import ToolSystem
    from model_harness.agent_framework import ReActFramework
    from model_harness.core.harness import ModelHarness

    # Build manually (showing plug-and-play composition)
    mesh = ProviderMesh(
        models=[
            ProviderConfig(
                model_id="kimi-k2.7-code",
                provider="kimi",
                api_base="https://api.moonshot.cn/v1",
                api_key_env="KIMI_API_KEY",
                cost_per_1k_input=0.001,
                cost_per_1k_output=0.002,
            ),
        ],
        default_strategy=RoutingStrategy.LEAST_COST,
    )

    tools = ToolSystem()

    @tools.register_tool(tags=["math"])
    def add(a: float, b: float) -> float:
        """Add two numbers."""
        return a + b

    @tools.register_tool(tags=["math"])
    def multiply(a: float, b: float) -> float:
        """Multiply two numbers."""
        return a * b

    @tools.register_tool(tags=["utility"])
    def final_answer(answer: str) -> str:
        """Provide the final answer. Call this when the task is complete."""
        return answer

    agent = ReActFramework(
        provider_mesh=mesh,
        tool_system=tools,
        max_steps=10,
        enable_planning=True,
        enable_self_correction=True,
    )

    harness = ModelHarness(
        provider_mesh=mesh,
        tool_system=tools,
        agent_framework=agent,
    )

    print(f"Capabilities: {harness.capabilities}")
    print(f"Agent stats: {harness.agent_framework.stats if harness.agent_framework else 'none'}")

    try:
        # This would work with a real API key
        result = await harness.query(
            "A store sells apples at $3 each and oranges at $5 each. "
            "If I buy 7 apples and 4 oranges, what is my total cost?",
            use_agent=True,
            tools=["math", "utility"],
            session_id="agent_demo",
        )
        print(f"\nAgent result: {result.message.content[:300]}")
        print(f"Steps: {result.tool_calls_made} | Cost: ${result.cost_usd:.6f}")
    except Exception as e:
        print(f"Agent query failed (expected if no API key): {e}")

    await harness.shutdown()


# ─── Demo 4: Workflow Engine ──────────────────────────────────

async def demo_workflow():
    """Define and execute a DAG workflow."""
    print("\n" + "=" * 60)
    print("DEMO 4: Workflow Engine — DAG Execution")
    print("=" * 60)

    from model_harness.tool_system import ToolSystem
    from model_harness.workflow_scheduler import DAGScheduler

    tools = ToolSystem()

    @tools.register_tool(tags=["transform"])
    def fetch_data(source: str) -> str:
        """Fetch data from a source."""
        return f"data_from_{source}: [100, 200, 300]"

    @tools.register_tool(tags=["transform"])
    def transform_data(data: str, operation: str) -> str:
        """Transform data using an operation."""
        if operation == "double":
            return "transformed: [200, 400, 600]"
        return f"transformed_{operation}: {data}"

    @tools.register_tool(tags=["output"])
    def save_result(data: str, destination: str) -> str:
        """Save data to a destination."""
        return f"Saved to {destination}: {data}"

    # Define a DAG workflow
    workflow = WorkflowDefinition(
        id="data_pipeline",
        name="ETL Data Pipeline",
        description="Fetch, transform, and save data",
        steps=[
            WorkflowStep(
                id="fetch",
                type=StepType.TOOL,
                config={"tool": "fetch_data", "args": {"source": "api"}},
            ),
            WorkflowStep(
                id="transform",
                type=StepType.TOOL,
                config={"tool": "transform_data", "args": {"data": "{{fetch.result}}", "operation": "double"}},
                depends_on=["fetch"],
            ),
            WorkflowStep(
                id="save",
                type=StepType.TOOL,
                config={"tool": "save_result", "args": {"data": "{{transform.result}}", "destination": "db"}},
                depends_on=["transform"],
            ),
        ],
    )

    scheduler = DAGScheduler(
        tool_system=tools,
        state_dir="data/workflows",
    )

    scheduler.register_workflow(workflow)
    print(f"Registered workflows: {[w['name'] for w in scheduler.list_workflows()]}")

    # Execute
    result = await scheduler.execute("data_pipeline")
    print(f"\nWorkflow result: success={result.success}")
    print(f"Run ID: {result.run_id}")
    for step_id, step_result in result.step_results.items():
        status = "✓" if step_result.get("success") else "✗"
        skipped = " (skipped)" if step_result.get("skipped") else ""
        print(f"  {status} {step_id}{skipped}: {step_result.get('result', step_result.get('error', ''))[:80]}")

    # Demo scheduling
    job_id = await scheduler.schedule_cron(
        "data_pipeline",
        "0 9 * * *",  # Every day at 9 AM
        inputs={"source": "daily_api"},
    )
    print(f"\nScheduled cron job: {job_id}")
    print(f"Scheduler stats: {scheduler.stats}")

    await scheduler.cancel_job(job_id)


# ─── Demo 5: Memory Systems ──────────────────────────────────

async def demo_memory():
    """Demonstrate the three-tier memory system."""
    print("\n" + "=" * 60)
    print("DEMO 5: Memory Systems — STM / MTM / LTM")
    print("=" * 60)

    from model_harness.memory_systems import TieredMemory
    from model_harness.core.interfaces import Message as Msg, MessageRole

    memory = TieredMemory(
        stm_enabled=True,
        mtm_enabled=True,
        ltm_enabled=True,
        ltm_vector_store="chromadb",
        data_dir="data",
    )

    # Initialize LTM
    await memory.initialize_ltm()

    # STM: Store conversation messages
    session = "demo_memory_session"
    memory.stm_write(session, Msg(role=MessageRole.USER, content="What is Python?"))
    memory.stm_write(session, Msg(role=MessageRole.ASSISTANT, content="Python is a programming language."))
    memory.stm_write(session, Msg(role=MessageRole.USER, content="Tell me more about its features."))

    recent = memory.stm_read(session, n=5)
    print(f"STM messages for session: {len(recent)}")
    for msg in recent:
        print(f"  [{msg.role.value}] {msg.content[:60]}...")

    # MTM: Session key-value store
    await memory.mtm_set(session, "language", "Python")
    await memory.mtm_set(session, "topic", "Programming", ttl_sec=3600)
    value = await memory.mtm_get(session, "language")
    print(f"\nMTM: language = {value}")

    # LTM: Semantic memory
    memory_id = await memory.ltm_store(
        "Python is known for its simplicity and readability.",
        metadata={"topic": "python", "category": "features"},
        importance=0.8,
    )
    await memory.ltm_store(
        "Python supports OOP, functional, and procedural paradigms.",
        metadata={"topic": "python", "category": "paradigms"},
        importance=0.7,
    )

    results = await memory.ltm_search("What are Python's features?", k=5)
    print(f"\nLTM search results: {len(results)}")
    for r in results:
        print(f"  [{r['score']:.2f}] {r['content'][:80]}")

    # Contextualization
    context = await memory.contextualize(session, "Python features")
    print(f"\nContextualized memory:\n{context}")

    print(f"\nMemory stats: {memory.stats}")


# ─── Demo 6: User Profiles ────────────────────────────────────

async def demo_profiles():
    """Demonstrate user personalization."""
    print("\n" + "=" * 60)
    print("DEMO 6: User Profiles — Personalization")
    print("=" * 60)

    from model_harness.user_profiles import UserProfileStore

    profiles = UserProfileStore()

    # Create a user profile
    await profiles.create_profile(
        user_id="user_123",
        display_name="Alice",
        preferences={"theme": "dark", "language": "python"},
    )

    # Record interactions (preference learning)
    await profiles.record_interaction(
        user_id="user_123",
        query="Write a Python function to sort a list",
        response="def sort_list(lst): return sorted(lst)",
        feedback="positive",
        model_used="kimi-k2.7-code",
    )
    await profiles.record_interaction(
        user_id="user_123",
        query="Explain list comprehensions in Python",
        response="[expr for item in iterable if condition]",
        feedback="positive",
        model_used="kimi-k2.7-code",
    )

    # Get learned preferences
    prefs = await profiles.get_preferences("user_123")
    print(f"Learned preferences: {prefs}")

    # Generate personalization context for system prompt
    context = await profiles.get_system_prompt_context("user_123")
    print(f"\nSystem prompt context:\n{context}")

    # Interaction history
    history = await profiles.get_history("user_123", limit=5)
    print(f"\nRecent interactions: {len(history)}")
    for h in history:
        print(f"  [{h['timestamp']}] {h['query'][:60]}... → {h.get('feedback', 'none')}")

    print(f"\nProfile stats: {profiles.stats}")


# ─── Demo 7: MCP Connection ───────────────────────────────────

async def demo_mcp():
    """Demonstrate MCP server connection (simulated)."""
    print("\n" + "=" * 60)
    print("DEMO 7: MCP Server Connection")
    print("=" * 60)

    from model_harness.tool_system import ToolSystem

    tools = ToolSystem()

    # Show how MCP servers are configured
    connection = MCPConnection(
        name="code_review",
        transport=MCPTransport.STDIO,
        command="python -m mcp_skills.code_review",
        timeout_sec=30.0,
    )

    print(f"MCP Connection: {connection.name}")
    print(f"  Transport: {connection.transport.value}")
    print(f"  Command: {connection.command}")

    # In a real deployment, this would discover tools:
    # await tools.connect_mcp_server(connection)
    # But since the MCP server isn't running, we'll simulate:
    print("\nIn production, connecting would:")
    print("  1. Spawn the MCP server subprocess")
    print("  2. Initialize the MCP session")
    print("  3. Call list_tools() to discover capabilities")
    print("  4. Import all tools with 'code_review.' prefix")
    print("  5. Tools become callable alongside local tools")

    print(f"\nTool system stats: {tools.stats}")


# ─── Demo 8: Full Plug-and-Play Composition ───────────────────

async def demo_plug_and_play():
    """Demonstrate the plug-and-play architecture."""
    print("\n" + "=" * 60)
    print("DEMO 8: Plug-and-Play Composition")
    print("=" * 60)

    from model_harness.core.harness import ModelHarness
    from model_harness.provider_mesh import ProviderMesh
    from model_harness.tool_system import ToolSystem

    # Create bare minimum
    mesh = ProviderMesh(
        models=[
            ProviderConfig(
                model_id="kimi-k2.7-code",
                provider="kimi",
                api_base="https://api.moonshot.cn/v1",
                api_key_env="KIMI_API_KEY",
                cost_per_1k_input=0.001,
                cost_per_1k_output=0.002,
            ),
        ],
    )

    harness = ModelHarness(provider_mesh=mesh)
    print(f"Before plugging in: {harness.capabilities}")

    # Plug in Tool System
    tools = ToolSystem()

    @tools.register_tool(tags=["demo"])
    def echo(message: str) -> str:
        """Echo back the message."""
        return f"Echo: {message}"

    harness.use(tools)
    print(f"After tools: {[k for k, v in harness.capabilities.items() if v]}")

    # Plug in Memory
    from model_harness.memory_systems import TieredMemory
    memory = TieredMemory(stm_enabled=True, mtm_enabled=True, ltm_enabled=True)
    harness.use(memory)
    print(f"After memory: {[k for k, v in harness.capabilities.items() if v]}")

    # Plug in Agent
    from model_harness.agent_framework import ReActFramework
    agent = ReActFramework(provider_mesh=mesh, tool_system=tools)
    harness.use(agent)
    print(f"After agent: {[k for k, v in harness.capabilities.items() if v]}")

    # Remove a module
    harness.remove("agent_framework")
    print(f"After removing agent: {[k for k, v in harness.capabilities.items() if v]}")

    # Re-plug it
    harness.use(agent)
    print(f"After re-plugging agent: {[k for k, v in harness.capabilities.items() if v]}")

    print("\n✓ Plug-and-play architecture confirmed!")

    await harness.shutdown()


# ─── Main ─────────────────────────────────────────────────────

async def main():
    """Run all demos."""
    print("=" * 60)
    print("MODEL HARNESS — Complete Demo Suite")
    print("=" * 60)
    print(f"Version: 1.0.0")
    print(f"Architecture: Monolithic Core + MCP Satellites")
    print()

    demos = [
        ("Plug-and-Play", demo_plug_and_play),
        ("Tools", demo_tools),
        ("Memory", demo_memory),
        ("Workflow", demo_workflow),
        ("Profiles", demo_profiles),
        ("MCP", demo_mcp),
        ("Minimal", demo_minimal),
        ("Agent", demo_agent),
    ]

    for name, demo_fn in demos:
        try:
            await demo_fn()
        except Exception as e:
            logger.exception("Demo '%s' failed: %s", name, e)

    print("\n" + "=" * 60)
    print("ALL DEMOS COMPLETE")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
