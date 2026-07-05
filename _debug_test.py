import sys, asyncio, json, traceback
sys.path.insert(0, '.')
from tests.test_phase3 import MockHarness, MockToolSystem, MockChatAdapter, _make_response
from model_harness.agents.planning import PlanningAgent

async def test():
    try:
        mh = MockHarness('test-model')
        mh.register_model('test-model')
        ts = MockToolSystem()
        ts.add_tool('calc', lambda x: eval(x), 'calc')
        pj = json.dumps([{'step': 1, 'action': 'Write', 'tool': 'w'},
                         {'step': 2, 'action': 'Test', 'tool': 't'}])
        a = MockChatAdapter([_make_response(content=pj)])
        mh.set_adapter('test-model', a)
        ag = PlanningAgent(mh, ts, model_id='test-model')
        ag._init_state('test goal', 'planner')
        print('Calling _generate_plan...')
        p, raw = await ag._generate_plan('test goal')
        print('Plan:', p)
        print('Raw:', raw[:80])
        return True
    except Exception as e:
        traceback.print_exc()
        print('ERROR:', e)
        return False

result = asyncio.run(test())
print('DONE, result:', result)
