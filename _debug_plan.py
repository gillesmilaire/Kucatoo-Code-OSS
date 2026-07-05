import sys, json, asyncio, traceback
sys.path.insert(0, '.')
from tests.test_phase3 import MockHarness, MockToolSystem, MockChatAdapter, _make_response
from model_harness.agents.planning import PlanningAgent

# Monkey-patch to trace the error
_orig_generate_plan = PlanningAgent._generate_plan
async def _traced_generate_plan(self, goal):
    print(f"[DEBUG] _generate_plan called with goal={goal[:50]!r}")
    try:
        result = await _orig_generate_plan(self, goal)
        print(f"[DEBUG] _generate_plan SUCCESS: {len(result[0])} plan steps")
        return result
    except Exception as e:
        print(f"[DEBUG] _generate_plan FAILED: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        raise
PlanningAgent._generate_plan = _traced_generate_plan

_orig_think = PlanningAgent._think
async def _traced_think(self, messages, tools=None, model_id=None):
    print(f"[DEBUG] _think called with {len(messages)} messages, tools={bool(tools)}")
    try:
        result = await _orig_think(self, messages, tools, model_id)
        print(f"[DEBUG] _think SUCCESS: content={result.get('content', '')[:100]!r}")
        return result
    except Exception as e:
        print(f"[DEBUG] _think FAILED: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        raise
PlanningAgent._think = _traced_think

async def main():
    plan_json = json.dumps([
        {"step": 1, "action": "Write the function", "tool": "write_file"},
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
    except Exception as e:
        traceback.print_exc()

asyncio.run(main())
