"""
Planning Agent (Phase 3) — Decomposes complex goals into structured plans.

Two-phase execution:
  Phase 1 — PLAN: The model generates a step-by-step plan as JSON
  Phase 2 — EXECUTE: Each plan step is executed using a ReAct sub-agent

Key behaviors:
  - Plan generation with tool awareness (AC-3.5)
  - Plan step failure triggers replanning (AC-3.6)
  - Original plan preserved in state for audit (AC-3.6)
  - Planning accuracy tracking via plan vs. execution trace (AC-3.7)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents import recommendations
from model_harness.agents.base import BaseAgent
from model_harness.core.redaction import redact_text
from model_harness.agents.dtos import (
    AgentStatus,
    AgentStep,
)

logger = logging.getLogger(__name__)


PLANNER_SYSTEM_PROMPT = """\
You are a planning agent. Your job is to decompose complex goals into \
executable step-by-step plans.

For each step in the plan, specify:
1. What action to take
2. Which tool to use (if any)
3. What information you expect to gain

Respond as a JSON array of step objects, for example:
[
    {{"step": 1, "action": "description", "tool": "tool_name", "expected_outcome": "..."}},
    {{"step": 2, "action": "description", "tool": "tool_name", "expected_outcome": "..."}}
]

Available tools:
{tool_descriptions}

IMPORTANT: Respond with ONLY the JSON array, no other text.
"""


class PlanningAgent(BaseAgent):
    """Agent that creates and follows structured plans.

    Phase 1: Generates a plan by querying the model.
    Phase 2: Executes each plan step using a ReAct sub-agent.

    Usage:
        agent = PlanningAgent(harness, tool_system, model_id="deepseek-flash")
        async for step in agent.run("Write and test a Fibonacci function"):
            print(f"Step {step.step_number}: {step.status.value}")
    """

    def __init__(
        self,
        harness: Any,
        tool_system: Any = None,
        *,
        model_id: Optional[str] = None,
        max_steps: int = 20,
        max_retries: int = 3,
        plan_model: Optional[str] = None,
        max_token_budget: int = 0,
        system_prompt: Optional[str] = None,
        enable_loop_detection: bool = True,
        loop_threshold: int = 3,
        sub_agent_max_steps: int = 20,
        auto_confirm_tools: bool = False,
        tools: Optional[list[str]] = None,
        mode: Any = None,
        images: Optional[list[str]] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
        memory_recall_enabled: bool = True,
        memory_write_enabled: bool = True,
        memory_recall_top_k: int = 5,
        memory_recall_max_tokens: int = 600,
        max_time_sec: float = 0.0,
    ):
        super().__init__(
            harness=harness,
            tool_system=tool_system,
            model_id=model_id,
            max_steps=max_steps,
            max_retries=max_retries,
            max_token_budget=max_token_budget,
            system_prompt=system_prompt,
            enable_loop_detection=enable_loop_detection,
            loop_threshold=loop_threshold,
            auto_confirm_tools=auto_confirm_tools,
            tools=tools,
            mode=mode,
            images=images,
            reasoning_effort=reasoning_effort,
            thinking=thinking,
            memory_recall_enabled=memory_recall_enabled,
            memory_write_enabled=memory_write_enabled,
            memory_recall_top_k=memory_recall_top_k,
            memory_recall_max_tokens=memory_recall_max_tokens,
            max_time_sec=max_time_sec,
        )
        self.plan_model = plan_model or model_id
        self.sub_agent_max_steps = sub_agent_max_steps

    def _default_system_prompt(self) -> str:
        return PLANNER_SYSTEM_PROMPT.format(
            tool_descriptions=self._get_tool_descriptions()
        )

    def _parse_plan(self, plan_response: str) -> list[dict]:
        """Parse the model's plan response into a list of step dicts.

        Handles:
          - Clean JSON arrays
          - JSON embedded in markdown code blocks
          - Plain text fallback (split by newlines)
        """
        text = plan_response.strip()

        # Try to extract JSON from code blocks
        if "```json" in text:
            start = text.index("```json") + 7
            end = text.rindex("```")
            text = text[start:end].strip()
        elif "```" in text:
            start = text.index("```") + 3
            end = text.rindex("```")
            text = text[start:end].strip()

        # Try to find the JSON array boundaries
        if "[" in text and "]" in text:
            start = text.index("[")
            end = text.rindex("]") + 1
            text = text[start:end]

        try:
            plan = json.loads(text)
            if isinstance(plan, list):
                return plan
            if isinstance(plan, dict):
                return [plan]
        except json.JSONDecodeError:
            pass

        # Fallback: split by newlines and create simple plan
        lines = [
            line.strip().lstrip("0123456789.-) ")
            for line in plan_response.strip().split("\n")
            if line.strip() and not line.strip().startswith(("#", "//"))
        ]
        if lines:
            return [{"step": i + 1, "action": line} for i, line in enumerate(lines)]

        return [{"step": 1, "action": plan_response.strip()}]

    async def _generate_plan(self, goal: str) -> tuple[list[dict], str]:
        """Generate a plan for the given goal.

        Returns:
            Tuple of (plan_steps, raw_response).
        """
        prompt_msg = (
            f"Create a detailed step-by-step plan to accomplish this goal:\n\n"
            f"{goal}\n\n"
            f"Respond with ONLY a JSON array of steps."
        )

        think_result = await self._think(
            messages=[{"role": "user", "content": prompt_msg}],
            tools=[],  # No tools during planning phase
            model_id=self.plan_model,
        )

        raw_response = think_result.get("content", "")
        token_usage = think_result.get("token_usage", {})

        if self.state:
            self.state.total_tokens += token_usage.get("total_tokens", 0)

        plan = self._parse_plan(raw_response)
        return plan, raw_response

    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the plan-and-solve loop for a given goal.

        Phase 1: Generate a structured plan.
        Phase 2: Execute each plan step using ReAct.

        Args:
            goal: The task/goal for the agent to accomplish.
            **kwargs: Optional overrides:
                - model_id: Override execution model
                - max_steps: Override max total steps

        Yields:
            AgentStep objects representing planning and execution steps.
        """
        # Initialize state
        self._init_state(goal, agent_type="planner")
        self.model_id = kwargs.get("model_id", self.model_id)
        todo_path = kwargs.get("todo_path")
        if todo_path:
            from pathlib import Path
            if Path(todo_path).exists():
                async for step in self._run_todo_document(
                    todo_path,
                    resume_checkpoint=kwargs.get("resume_checkpoint"),
                ):
                    yield step
                return

        collected_steps: list[AgentStep] = []
        total_start = time.time()

        # ── Phase 1: PLAN ─────────────────────────────────────────
        plan_step = AgentStep(
            step_number=0,
            thought=f"Creating plan for: {goal}",
            status=AgentStatus.THINKING,
        )
        yield plan_step
        collected_steps.append(plan_step)

        try:
            plan_steps_raw, raw_response = await self._generate_plan(goal)
        except Exception as e:
            plan_step.status = AgentStatus.FAILED
            plan_step.error = f"Plan generation failed: {e}"
            plan_step.observation = f"Error: {e}"
            self.state.add_step(plan_step)
            self.state.status = AgentStatus.FAILED
            yield plan_step
            await self._finalize_run_memory()
            return

        # Episodic memory: the recall happened inside the plan-generation
        # _think call; surface its notice on the plan step (the planner has
        # no regular think step to carry it).
        recall_record = (
            self.state.context.get("memory_recall") if self.state else None
        )
        if recall_record and recall_record.get("notice"):
            plan_step.notices.append(recall_record["notice"])

        # Store plan in state (AC-3.6: preserve original plan for audit)
        plan_actions = [
            s.get("action", f"Step {s.get('step', i + 1)}")
            for i, s in enumerate(plan_steps_raw)
        ]
        self.state.plan = plan_actions

        plan_step.thought = (
            f"Plan created with {len(plan_actions)} steps:\n"
            + "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(plan_actions))
        )
        plan_step.status = AgentStatus.COMPLETED
        plan_step.output = json.dumps(plan_steps_raw, indent=2, ensure_ascii=False)
        plan_step.duration_ms = (time.time() - total_start) * 1000
        self.state.add_step(plan_step)
        yield plan_step

        if todo_path:
            self._save_generated_todo(todo_path, goal, plan_steps_raw)
            async for step in self._run_todo_document(todo_path):
                yield step
            return

        # ── Phase 2: EXECUTE each plan step ───────────────────────
        # Import here to avoid circular import
        from model_harness.agents.react import ReActAgent

        executor = ReActAgent(
            harness=self.harness,
            tool_system=self.tool_system,
            model_id=self.model_id,
            max_steps=self.sub_agent_max_steps,
            max_token_budget=self.max_token_budget,
            enable_loop_detection=self.enable_loop_detection,
            loop_threshold=self.loop_threshold,
            auto_confirm_tools=self.auto_confirm_tools,
            tools=(list(self.allowed_tools) if self.allowed_tools is not None else None),
            mode=self.mode,
            images=self.images,
            reasoning_effort=self.reasoning_effort,
            thinking=self.thinking,
            memory_recall_enabled=self.memory_recall_enabled,
            memory_write_enabled=self.memory_write_enabled,
            memory_recall_top_k=self.memory_recall_top_k,
            memory_recall_max_tokens=self.memory_recall_max_tokens,
        )
        # Propagate the interactive handlers (permission/question flow) so
        # the execution sub-agent honors the same approval channel.
        executor.confirmation_handler = self.confirmation_handler
        executor.question_handler = self.question_handler
        executor.tool_gate_handler = self.tool_gate_handler

        global_step_num = 1
        original_plan = list(plan_actions)  # Preserve for audit (AC-3.6)

        for i, step_goal in enumerate(plan_actions):
            # Check budget
            if self.state.budget_exceeded:
                break

            # Check max steps
            if global_step_num > self.max_steps:
                break

            plan_exec_step = AgentStep(
                step_number=global_step_num,
                thought=f"Executing plan step {i + 1}/{len(plan_actions)}: {step_goal}",
                status=AgentStatus.THINKING,
            )
            yield plan_exec_step
            collected_steps.append(plan_exec_step)

            step_start = time.time()

            try:
                # Execute with sub-agent
                sub_steps = []
                sub_completed = False

                async for sub_step in executor.run(step_goal):
                    sub_step.step_number = global_step_num
                    sub_steps.append(sub_step)

                    # Track token usage
                    if self.state:
                        self.state.total_tokens += sub_step.token_usage.get(
                            "total_tokens", 0
                        )

                    # Budget check
                    if self._check_budget(sub_step.token_usage):
                        self.state.budget_exceeded = True
                        sub_step.status = AgentStatus.FAILED
                        sub_step.error = "Token budget exceeded"
                        self.state.add_step(sub_step)
                        yield sub_step
                        break

                    yield sub_step

                    if sub_step.status == AgentStatus.COMPLETED:
                        sub_completed = True
                    elif sub_step.status == AgentStatus.FAILED:
                        break

                plan_exec_step.duration_ms = (time.time() - step_start) * 1000

                # Check if plan step succeeded
                if not sub_completed:
                    # AC-3.6: Plan step failed → replan remaining steps
                    remaining_steps = original_plan[i + 1:]
                    if remaining_steps:
                        replan_step = AgentStep(
                            step_number=global_step_num,
                            thought=(
                                f"Plan step {i + 1} failed. "
                                f"Replanning remaining {len(remaining_steps)} steps."
                            ),
                            status=AgentStatus.THINKING,
                        )
                        yield replan_step
                        collected_steps.append(replan_step)

                        # Generate new plan for remaining steps
                        try:
                            new_plan_raw, _ = await self._generate_plan(
                                f"Original goal: {goal}\n"
                                f"Completed steps: {original_plan[:i + 1]}\n"
                                f"Remaining steps that need new approach: {remaining_steps}"
                            )
                            new_actions = [
                                s.get("action", f"Step {j}")
                                for j, s in enumerate(new_plan_raw)
                            ]
                            plan_actions = (
                                plan_actions[:i + 1] + new_actions
                            )
                            replan_step.status = AgentStatus.COMPLETED
                            replan_step.output = json.dumps(new_plan_raw, indent=2)
                        except Exception:
                            replan_step.status = AgentStatus.FAILED

                        replan_step.duration_ms = (time.time() - step_start) * 1000
                        self.state.add_step(replan_step)

                    plan_exec_step.status = AgentStatus.FAILED
                else:
                    plan_exec_step.status = AgentStatus.COMPLETED

                self.state.add_step(plan_exec_step)
                global_step_num += 1

            except Exception as e:
                plan_exec_step.status = AgentStatus.FAILED
                plan_exec_step.error = f"Plan step execution failed: {e}"
                plan_exec_step.observation = f"Error: {e}"
                plan_exec_step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(plan_exec_step)
                collected_steps.append(plan_exec_step)
                yield plan_exec_step

        # ── Final status ──────────────────────────────────────────
        all_completed = all(
            s.status == AgentStatus.COMPLETED
            for s in self.state.steps
            if s.step_number > 0
        )

        if all_completed and self.state.steps:
            self.state.status = AgentStatus.COMPLETED
        elif self.state.budget_exceeded:
            self.state.status = AgentStatus.FAILED
        else:
            self.state.status = (
                AgentStatus.COMPLETED
                if any(
                    s.status == AgentStatus.COMPLETED
                    for s in self.state.steps
                    if s.step_number > 0
                )
                else AgentStatus.FAILED
            )

        await self._finalize_run_memory()

    @staticmethod
    def _save_generated_todo(
        todo_path: str, goal: str, plan_steps: list[dict]
    ) -> None:
        """Render a generated plan as the persistent execution document."""
        from model_harness.agents.todo_doc import TodoDocument

        title = next((line.strip() for line in goal.splitlines() if line.strip()),
                     "Executable plan")
        lines = [f"# {title[:160]}", ""]
        def append_steps(steps: list[dict], depth: int = 0) -> None:
            for index, step in enumerate(steps, start=1):
                if isinstance(step, dict):
                    action = step.get("action") or step.get("step") or index
                    children = step.get("children") or step.get("todos") or []
                else:
                    action = step
                    children = []
                text = " ".join(str(action).split())
                if text:
                    lines.append("  " * depth + f"- [ ] {text}")
                if isinstance(children, list):
                    append_steps(children, depth + 1)
        append_steps(plan_steps)
        TodoDocument.parse("\n".join(lines) + "\n").save(todo_path)

    @staticmethod
    def _split_overlong_action(action: str) -> list[str]:
        """Break an overlong action into content-preserving verifiable parts."""
        if len(action) <= 400:
            return [action]
        remaining = action
        chunks: list[str] = []
        while len(remaining) > 340:
            cut = remaining.rfind("; ", 0, 340)
            if cut < 120:
                cut = remaining.rfind(". ", 0, 340)
            if cut < 120:
                cut = remaining.rfind(" and then ", 0, 340)
            if cut < 120:
                cut = remaining.rfind(" ", 0, 340)
            if cut <= 0:
                cut = 340
            chunks.append(remaining[:cut].strip())
            remaining = remaining[cut:].strip()
        if remaining:
            chunks.append(remaining)
        total = len(chunks)
        return [
            f"Part {index}/{total}: {chunk.rstrip(' .;')}; "
            "then run focused verification"
            for index, chunk in enumerate(chunks, start=1)
        ]

    async def _generate_todo_split(self, item: Any, executor: Any) -> list[str]:
        """Decompose one capped leaf into bounded, independently verified leaves."""
        brief = recommendations.resume_brief(executor.state.to_dict())
        prompt = (
            "A TODO leaf reached its execution step cap and must be split so "
            "work can continue without repeating completed work.\n\n"
            f"Original TODO {item.item_id}: {item.text}\n\n"
            f"{brief}\n\n"
            "Split ONLY the remaining work into 2–6 flat, independently "
            "verifiable leaves. Each leaf must name a concrete implementation "
            "or repair action and its narrow focused verification in the same "
            "leaf. Reuse existing artifacts; do not recreate them or repeat "
            "established research. Do not include broad final-suite validation, "
            "other TODO items, or a separate umbrella task. Respond with ONLY "
            "a JSON array of step objects with an 'action' field."
        )
        raw_steps, _ = await self._generate_plan(prompt)
        actions: list[str] = []
        for entry in raw_steps:
            if not isinstance(entry, dict) or not isinstance(entry.get("action"), str):
                raise ValueError("TODO split returned a non-object or missing action")
            actions.append(" ".join(entry["action"].split()))
        actions = [
            part for action in actions
            for part in self._split_overlong_action(action)
        ]
        if not 2 <= len(actions) <= 6:
            raise ValueError("TODO split must contain 2–6 leaf actions")
        if any(not action or len(action) > 400 for action in actions):
            raise ValueError("each TODO split action must contain 1–400 characters")
        return actions

    async def _run_todo_document(
        self, todo_path: str, resume_checkpoint: dict | None = None,
    ) -> AsyncIterator[AgentStep]:
        """Execute unchecked leaves, resuming an interrupted child when possible."""
        from model_harness.agents.todo_doc import TodoDocument

        self._active_executor = None
        document = TodoDocument.load(todo_path)
        leaves = document.leaves
        self.state.plan = [item.text for item in leaves]
        plan_step = AgentStep(
            step_number=0,
            thought=f"Executing TODO document: {todo_path}",
            status=AgentStatus.COMPLETED,
            output=todo_path,
        )
        self.state.add_step(plan_step)
        yield plan_step

        global_step_num = 1
        total_child_steps = 0
        max_child_steps = self.max_steps * self.sub_agent_max_steps
        auto_split_ids: set[str] = set()
        carry_brief = ""
        index = 0
        while index < len(leaves):
            item = leaves[index]
            index += 1
            if item.checked:
                continue
            if (global_step_num > self.max_steps
                    or total_child_steps >= max_child_steps):
                self.state.stop_reason = "max_steps"
                break

            plan_exec_step = AgentStep(
                step_number=global_step_num,
                thought=f"Executing TODO {item.item_id}: {item.text}",
                status=AgentStatus.THINKING,
            )
            yield plan_exec_step
            step_start = time.time()

            from model_harness.agents.react import ReActAgent
            executor = ReActAgent(
                harness=self.harness,
                tool_system=self.tool_system,
                model_id=self.model_id,
                max_steps=self.sub_agent_max_steps,
                max_token_budget=self.max_token_budget,
                enable_loop_detection=self.enable_loop_detection,
                loop_threshold=self.loop_threshold,
                auto_confirm_tools=self.auto_confirm_tools,
                tools=(list(self.allowed_tools) if self.allowed_tools is not None else None),
                mode=self.mode,
                images=self.images,
                reasoning_effort=self.reasoning_effort,
                thinking=self.thinking,
                memory_recall_enabled=self.memory_recall_enabled,
                memory_write_enabled=self.memory_write_enabled,
                memory_recall_top_k=self.memory_recall_top_k,
                memory_recall_max_tokens=self.memory_recall_max_tokens,
            )
            executor.confirmation_handler = self.confirmation_handler
            executor.question_handler = self.question_handler
            executor.tool_gate_handler = self.tool_gate_handler
            executor.verified_completion_latch = True
            executor.auto_split_on_cap = True
            self._active_executor = executor
            executor.checkpoint_handler = getattr(
                self, "checkpoint_handler", None)
            run_kwargs = {}
            saved = resume_checkpoint or {}
            saved_goal = (saved.get("agent_state") or {}).get("goal")
            saved_todo = (saved.get("config") or {}).get("todo_path")
            if saved_goal == item.text and saved_todo == todo_path:
                prior_messages = list(saved.get("messages") or [])
                brief = recommendations.resume_brief(
                    saved.get("agent_state") or {})
                if brief and not any(
                        message.get("content", "").startswith(
                            "[PRIOR WORK — do not repeat]")
                        for message in prior_messages):
                    prior_messages.append({"role": "user", "content": brief})
                run_kwargs = {
                    "prior_messages": prior_messages,
                    "resume_checkpoint": saved,
                }
            elif carry_brief:
                run_kwargs = {
                    "prior_messages": [{"role": "user", "content": carry_brief}]
                }
                carry_brief = ""

            try:
                async for sub_step in executor.run(item.text, **run_kwargs):
                    sub_step.step_number = global_step_num
                    if self.state:
                        self.state.total_tokens += sub_step.token_usage.get(
                            "total_tokens", 0)
                    yield sub_step
            except Exception as exc:
                total_child_steps += int(getattr(
                    executor, "steps_executed", 0) or 0)
                plan_exec_step.status = AgentStatus.FAILED
                plan_exec_step.error = f"TODO execution failed: {exc}"
                plan_exec_step.observation = f"Error: {exc}"
                plan_exec_step.duration_ms = (time.time() - step_start) * 1000
                self.state.add_step(plan_exec_step)
                self.state.status = AgentStatus.FAILED
                self.state.stop_reason = "failed"
                yield plan_exec_step
                break
            finally:
                self._active_executor = None

            child_step_count = int(getattr(executor, "steps_executed", 0) or 0)
            total_child_steps += child_step_count
            self.steps_executed = child_step_count
            self.effective_max_steps = getattr(
                executor, "effective_max_steps", self.sub_agent_max_steps)

            if executor.state.stop_reason == "split_requested":
                split_blocker = ""
                if item.item_id in auto_split_ids:
                    split_blocker = "automatic split was already attempted for this item"
                elif len(auto_split_ids) >= 3:
                    split_blocker = "automatic split limit (3) reached for this run"
                elif total_child_steps >= max_child_steps:
                    split_blocker = "cumulative TODO child step budget exhausted"
                if split_blocker:
                    plan_exec_step.status = AgentStatus.FAILED
                    plan_exec_step.error = split_blocker
                    plan_exec_step.observation = split_blocker
                    plan_exec_step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(plan_exec_step)
                    self.state.status = AgentStatus.FAILED
                    self.state.stop_reason = "max_steps"
                    yield plan_exec_step
                    break

                try:
                    child_texts = await self._generate_todo_split(item, executor)
                    new_leaves = document.split_leaf(item.item_id, child_texts)
                    document.save(todo_path)
                except Exception as exc:
                    detail = redact_text(f"{type(exc).__name__}: {exc}")[:400]
                    self.state.context["last_child_error"] = {
                        "item_id": item.item_id,
                        "reason": "split_failed",
                        "detail": detail,
                        "last_successful_action": "",
                    }
                    plan_exec_step.status = AgentStatus.FAILED
                    plan_exec_step.error = f"TODO split failed: {detail}"
                    plan_exec_step.observation = plan_exec_step.error
                    plan_exec_step.duration_ms = (time.time() - step_start) * 1000
                    self.state.add_step(plan_exec_step)
                    self.state.status = AgentStatus.FAILED
                    self.state.stop_reason = "failed"
                    yield plan_exec_step
                    break

                auto_split_ids.add(item.item_id)
                self.state.context["todo_auto_split_ids"] = sorted(auto_split_ids)
                self.state.context.setdefault("todo_auto_splits", []).append({
                    "item_id": item.item_id,
                    "reason": "split_requested",
                    "child_steps": child_step_count,
                    "children": child_texts,
                })
                self.state.plan = [entry.text for entry in document.leaves]
                split_step = AgentStep(
                    step_number=global_step_num,
                    thought=(
                        f"TODO {item.item_id} split into {len(new_leaves)} "
                        "verifiable subitems; continuing."
                    ),
                    status=AgentStatus.COMPLETED,
                    output=(
                        f"Split TODO {item.item_id} into {len(new_leaves)} "
                        "subitems; the parent remains unchecked."
                    ),
                    duration_ms=(time.time() - step_start) * 1000,
                )
                self.state.add_step(split_step)
                yield split_step
                handler = getattr(self, "checkpoint_handler", None)
                if handler is not None:
                    try:
                        handler(run=None, phase="committed", step=split_step)
                    except Exception:
                        logger.warning("TODO split checkpoint failed", exc_info=True)
                carry_brief = recommendations.resume_brief(
                    executor.state.to_dict())
                leaves[index - 1:index] = new_leaves
                index -= 1
                continue

            succeeded = (
                executor.state.status == AgentStatus.COMPLETED
                and executor.state.stop_reason == "completed"
            )
            if (succeeded and executor._has_successful_write()
                    and not executor._has_verifier_evidence()):
                succeeded = False

            plan_exec_step.duration_ms = (time.time() - step_start) * 1000
            if not succeeded:
                reason = (
                    executor.state.stop_reason
                    or "TODO did not complete with verification"
                )
                child_steps = getattr(executor.state, "steps", []) or []
                child_error = next(
                    (step.error for step in reversed(child_steps)
                     if step.error),
                    "",
                )
                last_action = next(
                    (step.action for step in reversed(child_steps)
                     if step.action and not step.error),
                    "",
                )
                detail = redact_text(child_error or reason)[:400]
                if child_error:
                    self.state.context["last_child_error"] = {
                        "item_id": item.item_id,
                        "reason": reason,
                        "detail": detail,
                        "last_successful_action": last_action,
                    }
                plan_exec_step.status = AgentStatus.FAILED
                plan_exec_step.error = detail
                plan_exec_step.observation = redact_text(
                    f"{reason}: {detail}")[:500]
                self.state.add_step(plan_exec_step)
                self.state.status = AgentStatus.FAILED
                self.state.stop_reason = executor.state.stop_reason or "failed"
                yield plan_exec_step
                break

            document.mark_complete(item.item_id)
            document.save(todo_path)
            plan_exec_step.status = AgentStatus.COMPLETED
            plan_exec_step.output = f"Completed TODO {item.item_id}: {item.text}"
            self.state.add_step(plan_exec_step)
            yield plan_exec_step
            global_step_num += 1

        if document.all_complete:
            self.state.status = AgentStatus.COMPLETED
            self.state.stop_reason = "completed"
            plan_step.output = f"All TODO items completed: {todo_path}"
        elif self.state.status != AgentStatus.FAILED:
            self.state.status = AgentStatus.FAILED
            self.state.stop_reason = self.state.stop_reason or "failed"
        await self._finalize_run_memory()
