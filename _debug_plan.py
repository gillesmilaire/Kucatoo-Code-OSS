import sys, json, asyncio, traceback
sys.path.insert(0, '.')
from tests.test_phase3 import MockHarness, MockToolSystem, MockChatAdapter, _make_response
from model_harness.agents.planning import PlanningAgent

async def main():
    plan_json = json.dumps([
        {"step": 1, "action": "Write the function", "tool": "write_file"},
        {"step": 2, "action": "Test the function", "tool": "execute_python"},
        {"step": 3, "action": "Verify the results", "tool": "read_file"},
    ])
    h = MockHarness("test-model")
    h.register_model("test-model")
    ts = MockToolSystem()
    adapter = MockChatAdapter([_make_response(content=plan_json)])
    h.set_adapter("test-model", adapter)

    agent = PlanningAgent(h, tool_system=ts, model_id="test-model", max_steps=5, sub_agent_max_steps=2)

    try:
        async for step in agent.run("Test task"):
            print(f"Step {step.step_number}: status={step.status.value}, error={step.error}")
            if step.observation:
                print(f"  observation={step.observation[:200]}")
    except Exception as e:
        traceback.print_exc()

asyncio.run(main())
