import sys, json, asyncio, traceback
sys.path.insert(0, '.')
from tests.test_phase3 import (
    MockHarness, MockToolSystem, MockChatAdapter, MockToolResult,
    _make_response, _make_tool_call, _collect_steps,
)
from model_harness.agents.reflective import ReflectiveAgent

async def main():
    call_count = {"n": 0}
    def flaky_tool(city=""):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise ValueError("Connection error")
        return {"city": city, "temp": 20}

    h = MockHarness("test-model")
    h.register_model("test-model")
    ts = MockToolSystem()
    ts._tools["flaky"] = {
        "func": flaky_tool,
        "openai_format": {
            "type": "function",
            "function": {
                "name": "flaky",
                "description": "Flaky tool",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        },
    }

    adapter = MockChatAdapter([
        _make_response(content="Let me try city A.", tool_calls=[_make_tool_call("flaky", {"city": "A"})]),
        _make_response(content=json.dumps({"assessment": "failure", "reasoning": "Connection error", "next_action": "retry", "revised_approach": "Try city B instead"})),
        _make_response(content="Let me try city B instead.", tool_calls=[_make_tool_call("flaky", {"city": "B"})]),
        _make_response(content=json.dumps({"assessment": "success", "reasoning": "Tool succeeded", "next_action": "complete", "revised_approach": ""})),
    ])
    h.set_adapter("test-model", adapter)

    agent = ReflectiveAgent(h, tool_system=ts, model_id="test-model", max_steps=10, max_retries=3)

    steps = []
    async for step in agent.run("Get data from flaky tool"):
        print(f"YIELDED: step={step.step_number} action={step.action} input={step.action_input} status={step.status.value} obs={step.observation} error={step.error}")
        steps.append(step)

    print(f"\nTotal steps collected: {len(steps)}")
    tool_steps = [s for s in steps if s.action == "flaky"]
    print(f"Tool steps: {len(tool_steps)}")
    for i, s in enumerate(tool_steps):
        print(f"  tool_step[{i}]: step={s.step_number} city={s.action_input.get('city')} status={s.status.value}")
    
    print(f"\nMock adapter call_count: {adapter.call_count}")

asyncio.run(main())
