"""
Agent Modes — explore / plan / write&test / write-no-test capability policies.

Each agent run operates in exactly one :class:`AgentMode`. The mode decides
which tools the agent may reach for and how its system prompt is framed:

  - ``EXPLORE``       — read-only investigation (code review, research).
  - ``PLAN``          — read-only, plus the special ``ask_user`` tool so the
                        agent can ask clarifying questions before producing a
                        structured plan.
  - ``WRITE_TEST``    — full tool access; write/execute actions still require
                        confirmation unless the caller opted into auto-confirm.
  - ``WRITE_NO_TEST`` — full tool access like ``WRITE_TEST``, but the model is
                        instructed not to run tests, validators, or builds
                        unless the user explicitly asks (prompt-driven only).

Enforcement lives in two places:

  1. :class:`~model_harness.tools.executor.ToolExecutor` rejects non-read-only
     tools when the active mode policy is read-only-only.
  2. :class:`~model_harness.agents.base.BaseAgent` appends the mode's
     ``system_prompt_addendum`` to the system message and (in PLAN mode)
     exposes the ``ask_user`` tool schema.

This module is intentionally dependency-free (stdlib only) so both the tool
layer and the agent layer can import it without import cycles.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class AgentMode(str, Enum):
    """Operating mode for an agent run (capability policy)."""

    EXPLORE = "explore"
    PLAN = "plan"
    WRITE_TEST = "write_test"
    WRITE_NO_TEST = "write_no_test"


@dataclass
class ModePolicy:
    """Capability policy attached to an :class:`AgentMode`.

    Attributes:
        allowed_read_only_only: If True, only tools whose spec declares
            ``read_only=True`` may execute in this mode — except when
            ``scoped_write_dirs`` is non-empty (see below).
        requires_approval_for_writes: If True, write/test actions require
            explicit user approval unless auto-confirm is on. (The
            confirmation gate itself lives on the tool /
            ``requires_confirmation`` — this flag documents mode intent.)
        system_prompt_addendum: Extra system-prompt text appended by the
            agent so the model understands the mode's constraints.
        scoped_write_dirs: Workspace-relative directories that the
            read-only modes nonetheless allow writing into (e.g.
            ``("docs/explore",)``). When set, a non-read-only tool may
            execute only if every path argument it writes through
            resolves inside one of these directories; tools without a
            recognized path argument (execute_python, run_command, git
            mutations, …) stay fully blocked. Empty tuple = the mode is
            strictly read-only. Enforcement lives in
            :class:`~model_harness.tools.executor.ToolExecutor`.
    """

    allowed_read_only_only: bool
    requires_approval_for_writes: bool
    system_prompt_addendum: str
    scoped_write_dirs: tuple[str, ...] = ()


POLICIES: dict[AgentMode, ModePolicy] = {
    AgentMode.EXPLORE: ModePolicy(
        allowed_read_only_only=True,
        requires_approval_for_writes=False,
        system_prompt_addendum=(
            "MODE: EXPLORE (read-only)\n"
            "You are in read-only investigation mode. Review code and gather "
            "information using read-only tools only (read_file, list_files, "
            "web_search). Cite your findings with concrete file paths and "
            "line references. You must NEVER modify, create, or delete "
            "project files — write and execute tools are unavailable in "
            "this mode. The ONLY exception: you may create or edit markdown "
            "notes under the docs/explore/ directory (e.g. to record "
            "investigation findings); paths outside docs/explore/ will be "
            "rejected by the executor."
        ),
        scoped_write_dirs=("docs/explore",),
    ),
    AgentMode.PLAN: ModePolicy(
        allowed_read_only_only=True,
        requires_approval_for_writes=False,
        system_prompt_addendum=(
            "MODE: PLAN (read-only + ask_user)\n"
            "You are in planning mode. Gather information with read-only "
            "tools, then produce a structured, step-by-step plan with a todo "
            "list. When multiple viable approaches exist or requirements are "
            "ambiguous, use the ask_user tool to ask the user clarifying "
            "questions (multiple-choice and/or open-ended) before finalizing "
            "the plan. You must NEVER modify, create, or delete project "
            "files — write and execute tools are unavailable in this mode. "
            "The ONLY exception: you may create or edit markdown documents "
            "under the docs/plan/ directory (e.g. to draft the plan); paths "
            "outside docs/plan/ will be rejected by the executor.\n"
            "To SAVE the plan, you MUST call the write_file tool with the "
            "full markdown document under docs/plan/ (e.g. "
            "docs/plan/<topic>-plan.md). Never claim a file was written or "
            "verified unless a real tool result confirms it — always read "
            "the file back with a read tool before declaring it saved.\n"
            "Plan-N.md files at the workspace root are transcripts of "
            "PREVIOUS runs (auto-saved final answers) — they are not your "
            "tool results and not evidence that anything was written or "
            "verified; ignore their claims about docs/plan files and verify "
            "from the actual workspace. Never fabricate tool output: do not "
            "write '[TOOL RESULT]' text in your thinking or final answer — "
            "only results the harness actually returns to you in THIS run "
            "count as real.\n"
            "If your reconnaissance shows that the thing the user asked you "
            "to change (an app, server, framework, file, or module) does NOT "
            "exist in this workspace, do not silently re-scope the "
            "objective: call the ask_user tool with a concrete question and "
            "options before writing any plan."
        ),
        scoped_write_dirs=("docs/plan",),
    ),
    AgentMode.WRITE_TEST: ModePolicy(
        allowed_read_only_only=False,
        requires_approval_for_writes=True,
        system_prompt_addendum=(
            "MODE: WRITE & TEST\n"
            "You may use all available tools, including writing files and "
            "executing code. Explain what you are doing for each file you "
            "create or modify. After writing code, run it (or its tests) to "
            "verify it works before declaring the task complete. Write and "
            "code-execution actions may require user approval before they "
            "run — if one is denied, respect the decision and adapt."
        ),
    ),
    AgentMode.WRITE_NO_TEST: ModePolicy(
        allowed_read_only_only=False,
        requires_approval_for_writes=True,
        system_prompt_addendum=(
            "MODE: WRITE (NO TEST)\n"
            "You may use all available tools, including writing files and "
            "executing code. Explain what you are doing for each file you "
            "create or modify. Do NOT run tests, test suites, validators, or "
            "build commands unless the user explicitly asks — just write the "
            "code and report what you changed. Write and code-execution "
            "actions may require user approval before they run — if one is "
            "denied, respect the decision and adapt."
        ),
    ),
}


def parse_mode(value: Any) -> AgentMode:
    """Parse ``value`` into an :class:`AgentMode`, tolerating bad input.

    Accepts the enum itself, its value (``"explore"``), its name
    (``"EXPLORE"``), and a few common aliases (``"write"``, ``"write-test"``).
    Anything unrecognized — including None — falls back to
    :attr:`AgentMode.EXPLORE`, the safest (read-only) mode.
    """
    if isinstance(value, AgentMode):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "write": AgentMode.WRITE_TEST,
            "writetest": AgentMode.WRITE_TEST,
            "test": AgentMode.WRITE_TEST,
            "writenotest": AgentMode.WRITE_NO_TEST,
            "read": AgentMode.EXPLORE,
            "readonly": AgentMode.EXPLORE,
        }
        if normalized in aliases:
            return aliases[normalized]
        for mode in AgentMode:
            if normalized in (mode.value, mode.name.lower()):
                return mode
    return AgentMode.EXPLORE
