"""Evidence handoffs and approval-only anti-duplication recommendations."""

from types import SimpleNamespace

from model_harness.agents.recommendations import (
    maybe_recommend,
    record_committed_step,
    respond_to_recommendation,
    restore_recommendations,
    resume_brief,
)
from model_harness.agents.react import ReActAgent
from tests.test_phase3 import MockHarness


def _agent(goal="Write docs/plan.md"):
    agent = ReActAgent(MockHarness())
    agent._init_state(goal)
    return agent


def _step(action, target, observation="result", error=None):
    return SimpleNamespace(
        action=action,
        action_input={"filepath": target},
        observation=observation,
        error=error,
    )


def test_research_stall_creates_one_card_without_injecting():
    agent = _agent()

    for path in ("a.py", "b.py", "c.py"):
        record_committed_step(agent, _step("read_file", path))

    pending = agent._pending_recommendations
    assert len(pending) == 1
    recommendation = next(iter(pending.values()))
    assert recommendation["status"] == "pending"
    assert "Stop further reconnaissance" in recommendation["proposed_instruction"]
    assert agent.pending_instructions == []

    assert maybe_recommend(agent) is None


def test_artifact_progress_resets_stall_and_prevents_card():
    agent = _agent()
    for path in ("a.py", "b.py"):
        record_committed_step(agent, _step("read_file", path))
    record_committed_step(agent, _step("write_file", "docs/plan.md", "written"))
    record_committed_step(agent, _step("read_file", "c.py"))

    assert maybe_recommend(agent) is None
    assert agent.state.context["evidence_handoff"]["artifacts"] == [
        {"path": "docs/plan.md", "status": "created"}
    ]


def test_research_only_objective_does_not_require_artifact():
    agent = _agent("Inspect the current architecture")
    for path in ("a.py", "b.py", "c.py"):
        record_committed_step(agent, _step("read_file", path))

    assert maybe_recommend(agent) is None


def test_accept_edit_once_and_duplicate_response_is_idempotent():
    agent = _agent()
    for path in ("a.py", "b.py", "c.py"):
        record_committed_step(agent, _step("read_file", path))
    request_id = next(iter(agent._pending_recommendations))

    record, error = respond_to_recommendation(
        agent, request_id, True, "Run the real snapshot now.")
    assert error == ""
    assert record["accepted_text"] == "Run the real snapshot now."
    assert agent.pending_instructions == ["Run the real snapshot now."]

    again, error = respond_to_recommendation(agent, request_id, True, "different")
    assert error == ""
    assert again["accepted_text"] == "Run the real snapshot now."
    assert agent.pending_instructions == ["Run the real snapshot now."]


def test_dismiss_does_not_inject_and_restore_keeps_decision():
    agent = _agent()
    for path in ("a.py", "b.py", "c.py"):
        record_committed_step(agent, _step("read_file", path))
    request_id = next(iter(agent._pending_recommendations))

    record, error = respond_to_recommendation(agent, request_id, False)

    assert error == ""
    assert record["status"] == "dismissed"
    assert agent.pending_instructions == []
    restore_recommendations(agent)
    assert request_id not in agent._pending_recommendations


def test_resume_brief_is_bounded_and_contains_next_action():
    agent = _agent()
    record_committed_step(agent, _step("read_file", "a.py", "useful evidence"))
    record_committed_step(agent, _step("write_file", "docs/plan.md", "written"))
    brief = resume_brief(agent.state.to_dict())

    assert brief.startswith("[PRIOR WORK — do not repeat]")
    assert "a.py" in brief
    assert "docs/plan.md (created)" in brief
    assert "Next action:" in brief
    assert "do not repeat established research" in brief


def test_empty_state_has_no_resume_brief():
    assert resume_brief({}) == ""
    assert resume_brief(None) == ""
