"""
Base Agent (Phase 3) — Abstract base class for all agent types.

Provides:
  - Shared message-building logic for the agent loop
  - Tool-call formatting helpers
  - System-prompt management
  - State lifecycle (create, persist, restore)
  - Token budget tracking (AC-3.17)
  - Cost tracking (AC-3.19)
  - Tool-execution abstraction via Phase 2 ToolSystem

Dependencies (constructor injection — AC-3.20):
  - harness: ModelHarness instance (for model queries)
  - tool_system: ToolSystem from Phase 2 (for tool registry + executor)
  - model_id: Which model to use for reasoning
"""

from __future__ import annotations

import json
import logging
import platform
import re
import time
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Optional

import inspect

from model_harness.agents.dtos import (
    AgentRunResult,
    AgentState,
    AgentStatus,
    AgentStep,
    LoopDetector,
    MissionContract,
)
from model_harness.agents.modes import AgentMode, POLICIES, parse_mode
from model_harness.agents.prompt_sections import (
    RunContext,
    build_default_assembler,
)
from model_harness.memory.dtos import (
    ADMISSION_CANDIDATE,
    ADMISSION_COMMITTED,
    estimate_tokens,
)
from model_harness.mesh.failures import should_failover

logger = logging.getLogger(__name__)
NL_JOIN = chr(10)


def _parse_tool_arguments(args_str: str) -> dict:
    """Parse only a complete JSON object; never rewrite string contents.

    Regex-based trailing-comma repair also matched inside quoted commands and
    URLs, silently changing what a tool executed. Malformed and non-object
    inputs retain the original text solely for an actionable error.
    """
    text = (args_str or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        parsed = None
    return parsed if isinstance(parsed, dict) else {"_raw": args_str}


def _raw_argument_error(tool_name: str, arguments: Any) -> Optional[str]:
    if not isinstance(arguments, dict) or set(arguments) != {"_raw"}:
        return None
    received = str(arguments.get("_raw"))[:200]
    return (
        f"Tool arguments for '{tool_name}' were not a valid JSON object, so "
        f"the tool was not run. Received: {received!r}. Resend '{tool_name}' "
        "with one JSON object containing its declared parameters."
    )


_RESERVED_EXECUTOR_CONTROLS = frozenset({
    "production_grant", "principal", "session_id", "run_id", "confirm",
    "mode", "allowed_tools",
})


class ToolQueryError(RuntimeError):
    """A structured tool query failed; continuing without tools is unsafe."""


class BaseAgent(ABC):
    """Abstract base class for all agents.

    Subclasses must implement:
      - _default_system_prompt() -> str
      - run(goal, **kwargs) -> AsyncIterator[AgentStep]

    The base class provides shared utilities for message building,
    tool execution, and state management.
    """

    def __init__(
        self,
        harness: Any,
        tool_system: Any = None,
        *,
        model_id: Optional[str] = None,
        max_steps: int = 10,
        max_retries: int = 3,
        max_token_budget: int = 0,
        system_prompt: Optional[str] = None,
        tools: Optional[list[str]] = None,
        enable_loop_detection: bool = True,
        loop_threshold: int = 3,
        auto_confirm_tools: bool = False,
        mode: Any = None,
        images: Optional[list[str]] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
        compaction_enabled: bool = True,
        compaction_threshold: float = 0.8,
        compaction_keep_recent: int = 6,
        compaction_model_id: Optional[str] = None,
        memory_recall_enabled: bool = True,
        memory_write_enabled: bool = True,
        memory_recall_top_k: int = 5,
        memory_recall_max_tokens: int = 600,
        max_time_sec: float = 0.0,
        user_id: str = "",
        skills_catalog_enabled: Optional[bool] = None,
        domain_context_enabled: Optional[bool] = None,
    ):
        self.harness = harness
        self.tool_system = tool_system
        self.model_id = model_id or getattr(
            harness.config, "default_model", None
        )
        # Step budgets come only from the caller or its persisted session.
        # Model profiles deliberately have no authority over this limit.
        self.max_steps = max_steps
        self.max_retries = max_retries
        self.max_token_budget = max_token_budget
        #: The most recent cross-provider substitution for this agent, or None.
        #: Read by the SSE layer so a step that continued on a different model
        #: says so instead of appearing to have used the one that failed.
        self.last_failover: Optional[dict] = None
        #: The model that actually served the most recent step. Equals
        #: ``model_id`` unless a cross-provider failover happened, in which case
        #: it is the substitute — cost attribution must use THIS, not the
        #: model the caller asked for.
        self.serving_model: Optional[str] = None
        # Wall-clock budget (0 = unlimited). The run loop checks elapsed
        # time each step and at 80/90% emits a cap_warning; crossing it
        # stops the run with stop_reason="max_time" and offers Continue.
        self.max_time_sec = max_time_sec
        self._system_prompt_override = system_prompt
        # None retains the legacy unrestricted catalog; an explicit empty
        # list is a real capability grant of no tools at all.
        self.allowed_tools = None if tools is None else frozenset(tools)
        self.enable_loop_detection = enable_loop_detection
        self.loop_threshold = loop_threshold
        # When True, auto-approve tools that declare requires_confirmation
        # (write_file, execute_python) during this agent's runs. Off by
        # default; interactive callers opt in.
        self.auto_confirm_tools = auto_confirm_tools
        # A missing-write guard escalates the NEXT structured request to
        # require a tool, preventing endless "I am writing" narration.
        self._force_tool_choice = False
        # Operating mode (explore / plan / write_test / write_no_test). None
        # keeps the full-access default; strings are parsed tolerantly.
        self.mode = parse_mode(mode) if mode is not None else AgentMode.WRITE_TEST
        # Optional base64 data-URLs folded into the first user message as
        # OpenAI content parts (vision-capable models only — the adapter
        # enforces that guard at call time).
        self.images = list(images) if images else None
        # Optional thinking-effort level passed through to the adapter on
        # every model call (adapter validates against the model's config).
        self.reasoning_effort = reasoning_effort
        # Optional Kimi K2.x-style thinking toggle, likewise forwarded and
        # adapter-validated.
        self.thinking = thinking
        # Context compaction (Phase D): when the estimated history size
        # crosses compaction_threshold * the model's max_context_window,
        # the oldest messages are replaced by a summary (cheap configured
        # model, or deterministic truncation when none is resolvable),
        # keeping the last compaction_keep_recent messages verbatim.
        self.compaction_enabled = compaction_enabled
        self.compaction_threshold = compaction_threshold
        self.compaction_keep_recent = compaction_keep_recent
        self.compaction_model_id = compaction_model_id
        # Episodic memory (pipeline continuity): when the harness has a
        # memory system plugged in (harness.memory_systems), recall relevant
        # memories at run start and inject a bounded "Relevant memory" block
        # into the system context; at run end persist an outcome episode
        # (success and failure). Both paths are fail-open — a memory error
        # is logged, never raised into the agent loop.
        self.memory_recall_enabled = memory_recall_enabled
        self.memory_write_enabled = memory_write_enabled
        self.memory_recall_top_k = memory_recall_top_k
        # Token cap for the injected recall block (not part of AgentConfig;
        # an internal bound like the compaction cut-off constants).
        self.memory_recall_max_tokens = memory_recall_max_tokens
        # Per-run prompt-section overrides (None = inherit the harness
        # config; False forces off — subagent children use this for a
        # lean context, §3.2 latency mitigation).
        self.skills_catalog_enabled = skills_catalog_enabled
        self.domain_context_enabled = domain_context_enabled
        # Optional identity of the user on whose behalf the agent runs
        # (set by the web layer for identified callers; "" for headless /
        # anonymous runs). Consumed by the user-profile prompt section.
        self.user_id = user_id
        # Prompt-section pipeline (§2.1 of the 2026-08-15 opportunities
        # plan): run-context blocks (project rules, mission contract,
        # dead-end recall, memory recall, SkillDAG, skills catalog, domain
        # context, user preferences) are registered providers assembled
        # around the base prompt — see _think() and
        # agents/prompt_sections.py. Callers may extend via
        # agent.prompt_sections.add(...).
        self.prompt_sections = build_default_assembler()
        # Optional async callbacks installed by the caller (the web layer):
        #   confirmation_handler(tool_name, arguments) -> bool
        #       Invoked when a confirmation-gated tool is about to be
        #       blocked; True re-executes with confirm=True.
        #   question_handler(question, choices, multi) -> answer | None
        #       Invoked for the `ask_user` tool (available in all modes
        #       when a handler is installed); None means the user did
        #       not answer (timeout/dismissed).
        #   tool_gate_handler(tool_name) -> (allowed: bool, message: str)
        #       Checked before EVERY tool call; when allowed is False the
        #       tool is refused with ``message`` as the observation. Used
        #       by the web layer for the bandwidth allowance.
        #   production_confirmation_handler(tool_name, arguments) -> grant | None
        #       Independent exact human-approval path for production tools.
        #       Only the web production_ops profile installs it; neither
        #       ordinary confirmation nor global auto-approve can invoke it.
        self.production_confirmation_handler: Any = None
        self.confirmation_handler: Any = None
        self.question_handler: Any = None
        self.tool_gate_handler: Any = None
        # Optional async callback installed by the caller (the web layer):
        #   step_gate_handler(step) -> None
        #       Awaited at the top of every step AND at the pre-tool
        #       checkpoint, before the queued tool executes. The web layer
        #       installs one only while an operator supervision session is
        #       armed for this run (operator/supervisor.py), so that session
        #       may hold the run (pause) or let it continue. MUST fail open:
        #       the loop awaits it, so a broken handler would stall the run —
        #       the supervisor gate is timeout-bounded on both ends.
        self.step_gate_handler: Any = None
        # Optional async callback installed by the caller (the web layer):
        #   mode_escalation_handler(from_mode, to_mode, tool_name, reason)
        #       -> AgentMode | None
        #       Invoked when a tool call is blocked by the active mode's
        #       read-only policy AND the executor computed a minimal mode
        #       that would allow it (Phase 2, 2026-09-03). Returns the
        #       approved new mode, or None for denial/timeout (the block
        #       reason is then fed to the model as the observation).
        self.mode_escalation_handler: Any = None
        # Escalation asks already made this run: {(from_mode, to_mode)}.
        # One ask per transition per run — a denied escalation is not
        # re-asked.
        self._escalation_asked: set[tuple[str, str]] = set()
        # Set True when the mode escalates mid-run: the next _think() then
        # rebuilds the system message so the model learns the new mode's
        # policy addendum (the system message is otherwise built once).
        self._system_stale = False
        # Mid-run instruction injection: the web layer (or any caller
        # holding a reference to the live agent) appends user text here;
        # the loop drains it into the message history at the start of
        # each step (see _drain_pending_instructions). Plain list —
        # append/pop(0) are GIL-atomic across threads.
        self.pending_instructions: list[str] = []
        # Cap warnings queued by the run loop (time/step/token thresholds
        # crossed). The web layer drains these into cap_warning SSE events
        # so the UI can beep + speak + toast before a hard cap lands.
        # Each entry: {kind, pct, elapsed, budget} (see _time_warning_pct).
        self._pending_cap_warnings: list[dict] = []
        self.state: Optional[AgentState] = None
        self._loop_detector = LoopDetector(threshold=loop_threshold)

    # ──────────────────────────────────────────────────────────────
    # Abstract interface
    # ──────────────────────────────────────────────────────────────

    @abstractmethod
    def _default_system_prompt(self) -> str:
        """Return the default system prompt for this agent type."""
        ...

    @abstractmethod
    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the agent loop for a given goal.

        Yields AgentStep objects as each step completes.
        Must be consumed as an async iterator.
        """
        ...  # pragma: no cover

    # ──────────────────────────────────────────────────────────────
    # System prompt management
    # ──────────────────────────────────────────────────────────────

    @property
    def system_prompt(self) -> str:
        """Get the active system prompt (override or default)."""
        if self._system_prompt_override:
            return self._system_prompt_override
        return self._default_system_prompt()

    def _system_prompt_with_mode(self) -> str:
        """System prompt plus the active mode's policy addendum, plus any
        model-profile addenda (mode_addenda[mode] right after the policy
        addendum, system_prompt_suffix at the very end — see
        model_harness/core/profiles.py).
        """
        from model_harness.core import profiles

        prompt = self.system_prompt
        addendum = POLICIES[self.mode].system_prompt_addendum
        if addendum:
            prompt = f"{prompt}\n\n{addendum}"
        mode_addendum = profiles.get_mode_addendum(self.model_id, self.mode.value)
        if mode_addendum:
            prompt = f"{prompt}\n\n{mode_addendum}"
        if self._is_debug_goal(getattr(self.state, "goal", "")):
            prompt += (
                "\n\nDEBUGGING EVIDENCE RULES: reproduce the failure and "
                "capture runtime evidence BEFORE broad reconnaissance. Then "
                "inspect only the implicated code, make one evidence-driven "
                "change, and rerun the same focused reproduction. netstat, "
                "process listings, broad searches, repeated reads, and probe "
                "rewrites are not diagnosis or verification. Prefer existing "
                "reproduction scripts; do not use inline Python on Windows."
            )
        prompt = f"{prompt}\n\n{self._environment_context()}"
        suffix = profiles.get_system_prompt_suffix(self.model_id)
        if suffix:
            prompt = f"{prompt}\n\n{suffix}"
        return prompt

    @staticmethod
    def _environment_context() -> str:
        """Facts about the execution environment the agent runs in.

        Agents were observed wasting steps probing the platform (e.g.
        running ``ls -la`` on Windows, which fails) because the system
        prompt never told them the OS. Stating it up front removes that
        trial-and-error and steers shell usage to the right syntax.
        """
        system = platform.system()  # 'Windows' / 'Linux' / 'Darwin'
        shell_hint = {
            "Windows": (
                "cmd.exe / PowerShell — use 'dir' (not 'ls'), "
                "backslash paths, 'type' to print a file"
            ),
            "Linux": "POSIX sh — use 'ls', forward-slash paths",
            "Darwin": "POSIX sh / zsh — use 'ls', forward-slash paths",
        }.get(system, "unknown — probe once with run_command if needed")
        lines = [
            "ENVIRONMENT",
            f"- Operating system: {system} ({platform.machine()})",
            f"- Shell: {shell_hint}",
        ]
        # Fold in what the detect_shell / detect_package_manager tools
        # would report. Agents were observed burning their first steps on
        # environment reconnaissance (detect_shell, detect_package_manager,
        # file_tree) before writing any code — stating it all up front
        # makes those probes unnecessary ("lazy recon").
        try:
            import shutil
            import sys

            from model_harness.tools.ported import common

            root = common.get_workspace_root()
            manifests = [
                f for f in (
                    "requirements.txt", "pyproject.toml", "Pipfile",
                    "package.json", "Cargo.toml", "go.mod",
                )
                if (root / f).is_file()
            ]
            managers = [
                b for b in ("pip", "npm", "yarn", "pnpm", "poetry",
                            "cargo", "go")
                if shutil.which(b)
            ]
            shells = [
                s for s in ("bash", "sh", "pwsh", "powershell")
                if shutil.which(s)
            ]
            lines += [
                f"- Python: {sys.version.split()[0]}",
                f"- Shells on PATH: {', '.join(shells) or 'none detected'}",
                f"- Workspace root: {root}",
                f"- Package manifests at root: "
                f"{', '.join(manifests) or 'none'}",
                f"- Package managers on PATH: "
                f"{', '.join(managers) or 'none detected'}",
                "- The facts above already cover detect_shell and "
                "detect_package_manager — do NOT spend steps on "
                "environment reconnaissance unless something here proves "
                "wrong.",
            ]
        except Exception:
            pass  # environment context is best-effort, never fatal
        if system == "Windows":
            lines.append(
                "- Process diagnostics: use tasklist /FI \"PID eq <pid>\" or "
                "PowerShell Get-CimInstance / Get-Process. Do not use WMIC; "
                "it is deprecated and often unavailable. If an executable is "
                "unavailable, switch approaches instead of retrying it."
            )
        lines.append(
            "- For listing or inspecting files, prefer the list_files and "
            "file_tree tools over run_command — they are faster and "
            "platform-independent."
        )
        return "\n".join(lines)

    @staticmethod
    def _step_budget_notices(
        step_num: int, max_steps: int, writes_done: int
    ) -> list[tuple[int, str]]:
        """Budget-awareness messages to inject at this step, if any.

        Returns a list of ``(pct, message)`` tuples for thresholds hit
        exactly at ``step_num`` (the caller tracks which pcts were already
        sent). Two kinds:

        - 50% scope checkpoint (runs >= 10 steps): forces an explicit
          scope reassessment — agents were observed treating oversized
          multi-milestone plans as one task and exhausting the budget
          mid-foundation without ever reconsidering scope.
        - 70%/90% wrap-up warnings (runs >= 15 steps): prioritize the
          core deliverables, skip polish.
        - FINAL STEP notice (runs >= 4 steps): at max_steps - 1, force
          finalization — eval evidence showed agents exhausting short
          budgets on "one more confirmation" and never emitting an answer.
        """
        notices: list[tuple[int, str]] = []
        if max_steps >= 4 and step_num == max_steps - 1:
            notices.append((99, (
                f"[FINAL STEP] You are at step {step_num}/{max_steps} — "
                f"after this step the run ends whether or not you have "
                f"answered. STOP exploring and give your final answer NOW "
                f"with what you have already gathered; do not call more "
                f"tools. An incomplete answer delivered beats a perfect "
                f"one never given."
            )))
        if max_steps >= 10:
            threshold = max(1, int(max_steps * 0.5))
            if step_num == threshold:
                remaining = max_steps - step_num
                notices.append((50, (
                    f"[CHECKPOINT] You have used {step_num}/{max_steps} "
                    f"steps (50%). {remaining} steps remain; files written "
                    f"so far: {writes_done}. STOP AND REASSESS SCOPE "
                    f"before continuing:\n"
                    f"1. Is the remaining work actually achievable in the "
                    f"remaining {remaining} steps?\n"
                    f"2. If not, narrow scope NOW: finish the single most "
                    f"important deliverable end-to-end and stop — do not "
                    f"start new milestones or optional work.\n"
                    f"3. If the goal is too large or ambiguous for this "
                    f"budget, use the ask_user tool to confirm which slice "
                    f"to deliver instead of guessing."
                )))
        if max_steps >= 15:
            for pct in (70, 90):
                threshold = int(max_steps * pct / 100)
                if step_num == threshold:
                    remaining = max_steps - step_num
                    notices.append((pct, (
                        f"[BUDGET] You have used {step_num}/{max_steps} "
                        f"steps ({pct}%). {remaining} steps remain. "
                        f"Files written so far: {writes_done}. "
                        f"Prioritize completing the most important remaining "
                        f"work. Skip optional polish (READMEs, docs, extra "
                        f"validation) if the core deliverables are not done."
                    )))
        return notices

    async def _offer_budget_extension(
        self,
        goal: str,
        max_steps: int,
        steps_done: int,
    ) -> int:
        """Ask the user whether to continue when the step budget runs out.

        Thin wrapper over :meth:`_offer_continue` kept for call-site
        stability. Returns the number of additional steps granted, or 0
        to stop.
        """
        result = await self._offer_continue(
            reason="max_steps",
            goal=goal,
            progress=f"{steps_done} steps done (cap {max_steps})",
        )
        # The granted amount is encoded in the chosen option ("… 20 more
        # steps"); _offer_continue already parsed it into result.amount.
        return result["amount"]

    # Cap reasons surfaced to the user and to AgentState.stop_reason.
    _CAP_REASONS = ("max_steps", "max_tokens", "max_time")

    # Degeneracy guard (2026-09-04, 18:39 live run): the run collapsed into
    # a repetition echo loop inside ONE think round — a single
    # "[TOOL RESULT]: Let me read the remaining files…" line repeated
    # hundreds of times, 291KB of thought, 63K completion tokens, until the
    # wall-clock cap killed it. The guard detects the pattern at the end of
    # the first degenerate round and aborts with stop_reason="degenerate_loop".
    _DEGENERATE_THOUGHT_MAX_CHARS = 100_000
    # Consecutive-run trigger: 3 identical lines in a row is already
    # degenerate (reflective._dedup_lines keeps at most 2 copies — the
    # harness's own precedent). Legit thoughts never repeat a line twice
    # in a row, so the low trigger costs no false positives.
    _DEGENERATE_RUN_LINES = 3
    # Fallback for INTERLEAVED loops (A/B/A/B…), which consecutive-run
    # detection cannot see: the most common normalized line must repeat
    # this many times AND make up >=50% of the round's lines.
    _DEGENERATE_REPEAT_LINES = 10
    _DEGENERATE_REPEAT_MIN_LEN = 15

    @staticmethod
    def _looks_degenerate(thought: str) -> bool:
        """True when a think round collapsed into a repetition loop.

        Checked on the RAW think content (before any postprocessing that
        collapses repeats), so the guard also fires when the loop would
        otherwise be neutralized and stored silently.
        """
        if len(thought) > BaseAgent._DEGENERATE_THOUGHT_MAX_CHARS:
            return True
        lines = [ln.strip() for ln in thought.splitlines() if ln.strip()]
        if not lines:
            return False
        norm = [" ".join(ln.lower().split()) for ln in lines]

        # Consecutive run (fast path — catches the straight echo loop).
        run = 0
        prev = None
        for ln in norm:
            if ln == prev:
                run += 1
                if (
                    run >= BaseAgent._DEGENERATE_RUN_LINES
                    and len(ln) >= BaseAgent._DEGENERATE_REPEAT_MIN_LEN
                ):
                    return True
            else:
                prev = ln
                run = 1

        # Interleaved-loop fallback (dominance over the whole round).
        if len(norm) < BaseAgent._DEGENERATE_REPEAT_LINES:
            return False
        from collections import Counter

        top, count = Counter(norm).most_common(1)[0]
        return (
            count >= BaseAgent._DEGENERATE_REPEAT_LINES
            and len(top) >= BaseAgent._DEGENERATE_REPEAT_MIN_LEN
            and count * 2 >= len(norm)
        )

    async def _offer_continue(
        self,
        *,
        reason: str,
        goal: str,
        progress: str,
    ) -> dict:
        """Ask the user whether to continue when ANY cap is hit.

        Generalized continuation gate for the three run caps (steps,
        tokens, time). Uses the same ``question_handler`` plumbing as the
        ``ask_user`` tool (installed by the web layer for all modes), so
        the prompt arrives as a normal question card in the UI.

        Args:
            reason: One of ``max_steps`` / ``max_tokens`` / ``max_time``.
            goal: The run goal (truncated for the prompt).
            progress: A short human-readable progress note, e.g.
                "12 steps done (cap 60)" or "28500 / 30000 tokens".

        Returns:
            ``{"continue": bool, "amount": int, "reason": str}``.
            ``amount`` is the granted extra budget (steps, tokens, or
            seconds — 0 when stopping). Headless (no handler) and
            timeout/dismiss always stop with amount 0.
        """
        stop = {"continue": False, "amount": 0, "reason": reason}
        if self.question_handler is None:
            return stop

        labels = {
            "max_steps": ("steps", [
                "Continue with 20 more steps",
                "Continue with 60 more steps",
                "Stop",
            ]),
            "max_tokens": ("tokens", [
                "Continue with 20,000 more tokens",
                "Continue with 60,000 more tokens",
                "Stop",
            ]),
            "max_time": ("seconds", [
                "Continue for 120 more seconds",
                "Continue for 300 more seconds",
                "Stop",
            ]),
        }
        kind, choices = labels.get(reason, ("", [
            "Continue", "Stop",
        ]))

        prompt = (
            f"Reached the {reason.replace('_', ' ')} cap "
            f"({progress}) without completing the goal: {goal[:200]}\n"
            f"Continue the run?"
        )
        try:
            answer = await self.question_handler(prompt, choices, False)
        except Exception:
            return stop  # never fatal — fall back to stopping
        if answer is None or str(answer).strip().lower() == "stop":
            return stop
        m = re.search(r"([\d,]+)", str(answer))
        amount = int(m.group(1).replace(",", "")) if m else 0
        if amount <= 0:
            return stop
        return {"continue": True, "amount": amount, "reason": reason}

    def _check_time_budget(self, run_start: float) -> bool:
        """True when the wall-clock budget has been exceeded this run.

        Returns False when ``max_time_sec <= 0`` (unlimited). Called from
        the run loops alongside the step and token checks.
        """
        if self.max_time_sec <= 0:
            return False
        return (time.time() - run_start) >= self.max_time_sec

    def _time_warning_pct(self, run_start: float) -> Optional[float]:
        """Return the highest crossed warning threshold (0.8 or 0.9), or None.

        Lets the run loop fire a ``cap_warning`` SSE event at 80% and 90%
        of the time budget (each once) so the user can react — or grant
        more time — before the hard cap. Returns the *int* percentage
        (80 or 90) for convenience; None when no budget is set or no new
        threshold has been crossed.
        """
        if self.max_time_sec <= 0:
            return None
        elapsed = time.time() - run_start
        pct = elapsed / self.max_time_sec
        if pct >= 0.9:
            return 0.9
        if pct >= 0.8:
            return 0.8
        return None

    def _drain_pending_instructions(self, messages: list[dict]) -> int:
        """Move queued mid-run user instructions into the message history.

        The web layer appends to ``self.pending_instructions`` while the
        run is in flight (``POST /api/agent/instruct``); the loop calls
        this at the start of each step, after each THINK, and between the
        think and tool execution (pre-tool checkpoint), so a steer queued
        during a slow think is reconsidered before acting or finishing.

        The instruction is framed as an active steering demand the model
        must reprioritize around, not a passive note — this addresses the
        "saw it but kept going" failure where the model finishes its
        existing plan before acknowledging the steer.

        Returns the number of instructions drained (0 = none queued).
        """
        count = 0
        while self.pending_instructions:
            text = self.pending_instructions.pop(0)
            count += 1
            messages.append({
                "role": "user",
                "content": (
                    f"[STEER FROM USER — act on this now] {text}\n"
                    "The user is actively steering you mid-run. Reconsider "
                    "your current and next action in light of this: keep "
                    "what is still useful, drop what is now irrelevant, and "
                    "do not continue with a plan this steer contradicts."
                ),
            })
            if self.state is not None:
                self.state.context.setdefault(
                    "delivered_instructions", []
                ).append(text)
        return count

    def _build_user_content(self, text: str) -> Any:
        """User-message content: plain string, or content parts with images.

        Vision models accept the OpenAI multipart form
        ``[{"type": "text", ...}, {"type": "image_url", ...}, ...]``; when no
        images are attached the plain string form is kept.
        """
        if not self.images:
            return text
        parts: list[dict] = [{"type": "text", "text": text}]
        for url in self.images:
            parts.append({"type": "image_url", "image_url": {"url": url}})
        return parts

    # ── File-action guard helpers ──────────────────────────────────
    # Shared by ReActAgent and ReflectiveAgent to refuse a premature
    # FINAL_ANSWER when the goal requires creating a file that hasn't
    # actually been written yet.

    _FILE_GOAL_KEYWORDS = re.compile(
        r"\b(create|write|save|generate|store|export|output|build|make|"
        r"produce|write_file|create_file)\b.*\b"
        r"(file|files|directory|folder|website|site|app|script|"
        r"\.txt|\.md|\.py|\.json|\.html|\.css|\.js|\.csv|\.yaml|\.yml|\.xml)\b",
        re.IGNORECASE,
    )

    # BLOCKED terminal state: the agent declines to claim completion when
    # verification is impossible or the objective underspecified. This is
    # a legitimate outcome (Argus-style stopping discipline), distinct
    # from failure — stop_reason="blocked".
    _BLOCKED_RE = re.compile(r"(?m)^\s*BLOCKED:")

    def _extract_blocked(self, text: str) -> str | None:
        """Return the BLOCKED explanation when the response declares a
        blocked terminal state at a line start, else None."""
        if not self._BLOCKED_RE.search(text or ""):
            return None
        body = re.split(self._BLOCKED_RE, text)[-1].strip().strip("`'\"")
        return body or "The agent declined to claim completion (blocked)."

    # Any tool that mutates files counts as a "save" for the file-action
    # guard. Previously only write_file/create_file/append_file counted,
    # so an agent that edited files via replace_in_file/apply_diff/etc.
    # was wrongly told it had "NOT actually called write_file yet" and
    # forced into redundant full-file rewrites.
    _WRITE_TOOL_ACTIONS = {
        "write_file", "create_file", "append_file",
        "append_to_file", "insert_lines", "replace_in_file",
        "apply_diff", "edit_file_line", "remove_line_range",
        "move_file", "copy_file",
    }

    # Explicit no-write directives ("Do NOT modify any files", "without
    # creating...") override the file-goal heuristic — otherwise a
    # read-only planning goal ("produce a plan naming the file to edit")
    # trips the write guard and the agent is trapped in a contradiction
    # loop until the step cap (observed across 3 models in evals).
    _NO_WRITE_DIRECTIVE = re.compile(
        r"\b(do not|don't|never|without)\b[^.\n]*\b"
        r"(modify|create|write|change|edit|delete|alter)\b",
        re.IGNORECASE,
    )

    def _needs_file_action(self, goal: str) -> bool:
        """True if the goal appears to require creating/writing a file."""
        goal = goal or ""
        if self._NO_WRITE_DIRECTIVE.search(goal):
            return False
        return bool(self._FILE_GOAL_KEYWORDS.search(goal))

    def _has_successful_write(self) -> bool:
        """True if a write/create tool has succeeded in this run."""
        if not self.state or not self.state.steps:
            return False
        for s in self.state.steps:
            if getattr(s, "action", None) in self._WRITE_TOOL_ACTIONS:
                if not getattr(s, "error", None):
                    return True
        return False

    # Verifier-class tools: a successful call to any of these is the
    # evidence that a written artifact was actually checked. Used by the
    # WRITE_TEST verification guard (_verification_nudge).
    _VERIFIER_TOOL_ACTIONS = {
        "run_tests", "run_python_script", "run_python_code",
        "validate_python_syntax", "validate_code_quality",
        "validate_runtime",
    }

    @staticmethod
    def _step_is_verifier(step) -> bool:
        """Accept goal-relevant successful checks, not mere process activity."""
        action = getattr(step, "action", None)
        if action in BaseAgent._VERIFIER_TOOL_ACTIONS:
            if not getattr(step, "error", None):
                return True
        if action == "run_command" and not getattr(step, "error", None):
            command = str(getattr(step, "action_input", {}) or "").lower()
            if not re.search(r"(?i)test|pytest|unittest|validat|build", command):
                return False
            output = str(getattr(step, "observation", "") or "").lower()
            if re.search(r"(?i)\b(failed|error|exception|traceback)\b", output):
                if "0 failed" not in output and "no errors" not in output:
                    return False
            return True
        return False

    def _has_verifier_evidence(self) -> bool:
        """True if goal-relevant verification has succeeded in this run."""
        if not self.state or not self.state.steps:
            return False
        return any(self._step_is_verifier(s) for s in self.state.steps)

    def _has_tool_evidence(self) -> bool:
        """True if ANY tool call has succeeded in this run.

        Used for memory admission: tool-backed episodes are committed,
        pure-prose episodes are stored as candidates (invisible to recall
        until committed via POST /api/memory/commit).
        """
        if not self.state or not self.state.steps:
            return False
        for s in self.state.steps:
            if getattr(s, "action", None) and not getattr(s, "error", None):
                return True
        return False

    # Cap on verification-guard rejections per run (same discipline as the
    # leaked-markup nudge cap in the agent loops): after this many nudges
    # the loop stops fighting and accepts the answer — the Verified: /
    # Not verified: close-out convention already forces honesty about what
    # was actually checked.
    _MAX_VERIFICATION_NUDGES = 2

    async def _manual_verification_gate(self, goal: str) -> str:
        """Ask the user to verify a claimed fix before accepting completion.

        Returns ``not_applicable``, ``confirmed``, ``interrupted`` or
        ``retry:<feedback>``. No question handler (headless runs) means no
        behavior change. A rejected answer becomes new run context instead of
        an automatic success claim.
        """
        if (not getattr(self, "manual_verification_enabled", True)
                or self.question_handler is None or not self._has_successful_write()):
            return "not_applicable"
        prompt = {
            "text": "The agent says the fix or new feature is ready. "
                    "Confirm it works, or report that it is not fixed.",
            "voice_text": (
                "Please confirm the fix or new feature. Say confirmed fixed "
                "if it works, or not fixed and explain what is still wrong."
            ),
        }
        try:
            answer = await self.question_handler(
                prompt, ["Confirmed fixed", "Not fixed"], False)
        except Exception:
            return "interrupted"
        if answer is None:
            return "interrupted"
        normalized = str(answer).strip().lower()
        if normalized == "confirmed fixed":
            self.state.context["manual_verification"] = {
                "status": "confirmed", "goal": goal[:300],
            }
            self.state.context["verification_source"] = "user"
            return "confirmed"
        if normalized != "not fixed":
            return "interrupted"
        try:
            detail = await self.question_handler({
                "text": "What is still not working? Include any visible error "
                        "or missing behavior you want the agent to fix next.",
                "voice_text": "What is still not working?",
            }, [], False)
        except Exception:
            return "interrupted"
        if detail is None:
            return "interrupted"
        feedback = str(detail).strip()
        return "retry:" + (feedback or "The user says the fix is not complete.")

    def _verification_nudge(self) -> Optional[str]:
        """Verification guard (WRITE_TEST): reject a FINAL_ANSWER when the
        run wrote something but has no verifier-class evidence yet.

        Returns the rejection observation to feed back as an OBSERVING
        step, or None when the answer may be accepted. Rejections are
        capped at ``_MAX_VERIFICATION_NUDGES`` per run (counter in
        ``state.context``, like the other run-scoped counters); past the
        cap the answer is accepted. Modes other than WRITE_TEST and runs
        with no writes are unaffected.
        """
        if self.state is None:
            return None
        if self.mode != AgentMode.WRITE_TEST:
            return None
        if not self._has_successful_write() or self._has_verifier_evidence():
            return None
        nudges = self.state.context.get("verification_nudges", 0)
        if nudges >= self._MAX_VERIFICATION_NUDGES:
            return None
        self.state.context["verification_nudges"] = nudges + 1
        return (
            "You wrote a file this run, but you have NOT obtained goal-relevant "
            "verification evidence with a verifier tool yet. In WRITE & TEST "
            "mode a write must be verified before the task is complete: run "
            "run_tests or the narrowest relevant validation, build, or runtime "
            "reproduction and check its result before emitting FINAL_ANSWER. "
            "If verification is genuinely "
            "impossible (e.g. no test suite exists and the artifact cannot "
            "be executed), do NOT claim completion — respond at a line "
            "start with 'BLOCKED: <why it cannot be verified, and what WAS "
            "verified>' instead."
        )

    # ── Repeat-call cache invalidation ─────────────────────────────
    # The ReAct/Reflective loops cache each executed call (tool + args)
    # and answer exact repeats with the earlier result. That result goes
    # STALE when a later tool mutates the file the read was about (an
    # agent that edited PRD.md and re-read it was handed the pre-edit
    # content). A successful mutating call therefore drops cached
    # read-tool entries that reference the mutated path.

    _MUTATING_TOOL_ACTIONS = _WRITE_TOOL_ACTIONS | {"delete_file"}
    _FILE_REVISION_READ_ACTIONS = {
        "read_file", "read_file_lines", "read_pdf", "file_exists",
        "compare_file_content",
    }
    _DIRECTORY_REVISION_READ_ACTIONS = {
        "list_files", "find_files", "file_tree", "grep_search",
    }
    _READ_TOOL_ACTIONS = (
        _FILE_REVISION_READ_ACTIONS | _DIRECTORY_REVISION_READ_ACTIONS
    )
    _READ_PATH_ARGUMENTS = {
        "read_file": ("filepath", "path"),
        "read_file_lines": ("filepath", "path"),
        "read_pdf": ("filepath", "path"),
        "file_exists": ("filepath", "path"),
        "compare_file_content": ("filepath", "path"),
        "list_files": ("directory", "path"),
        "find_files": ("directory", "path"),
        "file_tree": ("directory", "path"),
        "grep_search": ("path", "directory", "filepath"),
    }

    def _read_call_revision(
        self, action: str, action_input: dict | None
    ) -> str | None:
        """Return the current workspace revision a cached read depends on.

        File reads use ``mtime_ns`` and size; directory/search reads use the
        directory's ``mtime_ns``. Unresolvable, traversal, and stat-failure
        cases return ``None`` so the caller always re-executes the tool.
        """
        if action not in self._READ_TOOL_ACTIONS:
            return None
        arguments = action_input or {}
        raw_path = next(
            (arguments[name] for name in self._READ_PATH_ARGUMENTS[action]
             if isinstance(arguments.get(name), str) and arguments[name]),
            None,
        )
        if raw_path is None:
            if action not in self._DIRECTORY_REVISION_READ_ACTIONS:
                return None
            raw_path = "."
        try:
            from model_harness.tools.ported import common

            path = common.resolve_path(raw_path, action)
        except Exception:
            return None
        kind = (
            "directory" if action in self._DIRECTORY_REVISION_READ_ACTIONS
            else "file"
        )
        try:
            stat = path.stat()
        except FileNotFoundError:
            return f"{kind}:{path}:missing"
        except Exception:
            return None
        if kind == "directory":
            return f"{kind}:{path}:{stat.st_mtime_ns}"
        return f"{kind}:{path}:{stat.st_mtime_ns}:{stat.st_size}"

    def _invalidate_read_cache(
        self, executed_calls: dict, action_input: dict | None,
        call_revisions: dict | None = None,
    ) -> None:
        """Drop cached read-tool results a file mutation may have staled.

        Only entries whose cached call mentions one of the mutated path
        arguments are dropped; if no path can be extracted, all read-tool
        entries are dropped to be safe.
        """
        paths = [
            str(v) for v in (action_input or {}).values()
            if isinstance(v, str) and v and ("/" in v or "\\" in v or "." in v)
        ]
        for key in list(executed_calls):
            tool = key.split("\x00", 1)[0]
            if tool not in self._READ_TOOL_ACTIONS:
                continue
            if not paths or any(p in key for p in paths):
                del executed_calls[key]
                if call_revisions is not None:
                    call_revisions.pop(key, None)

    # ── Leaked-markup detection ────────────────────────────────────
    # Some models emit a tool call or reasoning block as *text* in the
    # content field instead of a native structured tool_call (observed:
    # DeepSeek DSML markup, stray <thought> tags). The adapter only
    # parses native tool_calls, so these arrive as a "no tool call"
    # response and would otherwise terminate the run with garbage as the
    # final answer. The run loops detect this and nudge the model to
    # re-issue a proper tool call instead of terminating.

    # Fix 8 (2026-09-04): also the bare pipe-form variants without the
    # DSML prefix (observed leaking into customer-facing answers:
    # <｜tool_calls｜> … <｜invoke name="read_file"｜> …) and ASCII-pipe forms.
    _LEAKED_MARKUP_RE = re.compile(
        r"<[\uFF5C\s|]*DSML[\uFF5C\s|]*"   # DeepSeek DSML: <｜DSML｜tool_calls>…
        r"|<[\uFF5C\s|]*tool_calls[\uFF5C\s|]*/?>"
        r"|<\s*thought\s*>"
        r"|<[\uFF5C\s|]*invoke\b"
        r"|<\s*antml:",           # Anthropic-style markup
        re.IGNORECASE,
    )

    def _looks_like_leaked_markup(self, text: str) -> bool:
        """True if content looks like a malformed tool-call / reasoning
        emission rather than a genuine final answer."""
        return bool(self._LEAKED_MARKUP_RE.search(text or ""))

    @staticmethod
    def _strip_leaked_markup(text: str) -> str:
        """Best-effort removal of leaked markup blocks from a final answer
        so a terminated run doesn't surface raw DSML/XML as its output.

        Static so the web layer (direct chat) can reuse it without an
        agent instance (fix 8)."""
        cleaned = text or ""
        # Full pipe/ASCII tags FIRST — the main RE eats the opening '<'
        # of these fragments, so it must not run before them. The optional
        # slash may be followed by a full-width pipe (</｜parameter｜>).
        cleaned = re.sub(
            r"<[\uFF5C\s|]*(?:/[\uFF5C\s|]*)?"
            r"(parameter|invoke|tool_calls|thought)"
            r"[\uFF5C\s|]*[^>]*>",
            "",
            cleaned,
        )
        cleaned = BaseAgent._LEAKED_MARKUP_RE.sub("", cleaned)
        # Drop dangling DSML/XML closing tags and parameter fragments.
        cleaned = re.sub(r"</?(parameter|invoke|antml:[^>]+)>", "", cleaned)
        return cleaned.strip()

    # ──────────────────────────────────────────────────────────────
    # Shared run-loop scaffolding (§2.2 Phase 1, 2026-08-15)
    #
    # Extracted verbatim from the ReAct/Reflective loops, which had
    # duplicated this entire flow (the file-action honesty guard alone
    # was copy-pasted four times across the two files — see the
    # opportunities plan §2.2). One implementation now serves both
    # loops; the loops keep only what genuinely differs (reflection,
    # BLOCKED check order, repeat-cache policy).
    # ──────────────────────────────────────────────────────────────

    _FILE_ACTION_GUARD_OBSERVATION = (
        "You claimed the task is done and a file was saved, "
        "but you have NOT actually called write_file yet this "
        "run. Printing the file's contents in your answer does "
        "NOT create it. If you still need to gather content "
        "(e.g. finish reading a document — read_pdf supports "
        "start_page for later pages), call those tools FIRST. "
        "You MUST then call the write_file tool with "
        "the full content and the correct path before the task "
        "is complete. Do not emit FINAL_ANSWER until write_file "
        "has returned success."
    )

    _MARKUP_NUDGE_OBSERVATION = (
        "Your last response contained a tool call encoded "
        "as plain text/markup, which could not be executed. "
        "Re-issue the tool call using the proper tool-calling "
        "format (do not write the call as text)."
    )

    _REPEAT_NUDGE_TEMPLATE = (
        "You already called '{action}' with these "
        "exact arguments earlier in this run; the result "
        "has not changed. Earlier result: {earlier}\n"
        "Use that result to continue, or respond with "
        "your final answer now."
    )

    def _seed_run_messages(
        self, goal: str, prior_messages: Optional[list[dict]]
    ) -> list[dict]:
        """Build the run's initial message history.

        A fresh run starts with the goal as the first user message; a
        RESUME (Continue after a cap-hit) is seeded with the prior run's
        persisted message history plus a continuation note, so the agent
        keeps its context across the stop/resume boundary. Also exposes
        ``self._messages`` for the web layer's run-end persistence.
        """
        if prior_messages:
            messages: list[dict] = [dict(m) for m in prior_messages]
            messages.append({
                "role": "user",
                "content": (
                    "[CONTINUING AFTER A CAP] The run was stopped at a cap. "
                    "Resume the task from where it left off; do not redo "
                    "already-completed work."
                ),
            })
        else:
            messages = [
                {"role": "user", "content": self._build_user_content(goal)},
            ]
        self._messages = messages
        return messages

    def _reject_with_observation(
        self,
        step: AgentStep,
        observation: str,
        messages: list[dict],
        collected_steps: list,
        thought: str,
        step_start: float,
        *,
        reasoning_content: Any = None,
        include_reasoning: bool = True,
    ) -> None:
        """Shared guard-rejection flow: record a synthetic OBSERVING step
        and feed it back as the next user message.

        Used by the file-action guard, the verification guard, and the
        leaked-markup nudge in both agent loops. The caller yields the
        step and ``continue``s its loop afterwards (a helper cannot
        yield on the caller's behalf).
        """
        if observation == self._FILE_ACTION_GUARD_OBSERVATION:
            self._force_tool_choice = True
        step.observation = observation
        step.status = AgentStatus.OBSERVING
        step.duration_ms = (time.time() - step_start) * 1000
        self.state.add_step(step)
        collected_steps.append(step)
        assistant_msg: dict = {"role": "assistant", "content": thought}
        if include_reasoning and reasoning_content:
            assistant_msg["reasoning_content"] = reasoning_content
        if thought.strip():
            messages.append(assistant_msg)
        messages.append({"role": "user", "content": step.observation})

    def _complete_terminal_step(
        self,
        step: AgentStep,
        output: Any,
        collected_steps: list,
        step_start: float,
        stop_reason: Optional[str] = None,
    ) -> None:
        """Shared terminal-completion flow: mark the step and run state
        COMPLETED (optionally recording ``stop_reason``). The caller
        yields the step, finalizes run memory, and returns."""
        step.output = output
        step.status = AgentStatus.COMPLETED
        step.duration_ms = (time.time() - step_start) * 1000
        self.state.add_step(step)
        self.state.status = AgentStatus.COMPLETED
        if stop_reason is not None:
            self.state.stop_reason = stop_reason
        collected_steps.append(step)

    def _synthesize_cap_failure(
        self,
        goal: str,
        override_max_steps: int,
        collected_steps: list,
        run_start: float,
    ) -> AgentStep:
        """Shared cap-exhaustion flow: synthesize the final FAILED step
        after the user declined a Continue (stop_reason was set on the
        breaking path). Records the step on the state; the caller yields
        it and finalizes run memory."""
        if self.state.stop_reason is None:
            self.state.stop_reason = "max_steps"
        reason_label = self.state.stop_reason.replace("_", " ")
        elapsed_s = time.time() - run_start
        final_step = AgentStep(
            step_number=override_max_steps + 1,
            thought=(
                f"Reached the {reason_label} cap without completing "
                f"goal: {goal}"
            ),
            status=AgentStatus.FAILED,
            output=(
                f"Stopped at the {reason_label} cap. "
                f"Completed {len(collected_steps)} steps "
                f"({elapsed_s:.0f}s). "
                f"Last status: "
                f"{collected_steps[-1].status.value if collected_steps else 'none'}. "
                f"Use Continue to resume from here."
            ),
        )
        self.state.add_step(final_step)
        self.state.status = AgentStatus.FAILED
        collected_steps.append(final_step)
        return final_step


    async def _run_time_cap_gate(
        self,
        *,
        goal: str,
        messages: list[dict],
        collected_steps: list,
        run_start: float,
        time_warned: set,
    ) -> tuple[bool, float]:
        """Shared wall-clock cap gate (S2.2 Phase 2, extracted verbatim
        from both agent loops).

        Pre-cap warnings at 80%/90% (each once, tracked in
        ``time_warned``), then the cap itself offers a Continue prompt
        before stopping. Returns ``(break_loop, run_start)`` — on a
        granted extension the budget grows and ``run_start`` is rebased
        so the new window warns too.
        """
        if self.max_time_sec <= 0:
            return False, run_start
        pct = self._time_warning_pct(run_start)
        if pct is not None and pct not in time_warned:
            time_warned.add(pct)
            elapsed = time.time() - run_start
            messages.append({
                "role": "user",
                "content": (
                    f"[TIME BUDGET WARNING] {int(pct * 100)}% of the "
                    f"{self.max_time_sec:.0f}s time budget used "
                    f"({elapsed:.0f}s). Prioritize finishing the "
                    f"most important remaining work."
                ),
            })
            self._pending_cap_warnings.append({
                "kind": "max_time",
                "pct": pct,
                "elapsed": round(elapsed, 1),
                "budget": self.max_time_sec,
            })
        if not self._check_time_budget(run_start):
            return False, run_start
        if (collected_steps
                and collected_steps[-1].status == AgentStatus.COMPLETED):
            return True, run_start
        grant = await self._offer_continue(
            reason="max_time",
            goal=goal,
            progress=f"{time.time() - run_start:.0f}s elapsed "
                     f"(cap {self.max_time_sec:.0f}s)",
        )
        if not grant["continue"]:
            if self.state:
                self.state.stop_reason = "max_time"
            return True, run_start
        run_start = time.time() - (
            self.max_time_sec - grant["amount"]
            if grant["amount"] < self.max_time_sec else 0
        )
        self.max_time_sec += grant["amount"]
        time_warned.clear()
        return False, run_start

    async def _run_step_cap_gate(
        self,
        *,
        goal: str,
        messages: list[dict],
        collected_steps: list,
        override_max_steps: int,
        budget_warned: set,
    ) -> tuple[bool, int]:
        """Shared step-cap gate (S2.2 Phase 2, extracted verbatim from
        both agent loops).

        Returns ``(break_loop, override_max_steps)`` — a granted
        extension raises the ceiling and re-arms the wrap-up notices
        (tracked in ``budget_warned``).
        """
        if (collected_steps
                and collected_steps[-1].status == AgentStatus.COMPLETED):
            return True, override_max_steps
        extension = await self._offer_budget_extension(
            goal, override_max_steps, len(collected_steps)
        )
        if extension <= 0:
            return True, override_max_steps
        override_max_steps += extension
        budget_warned.clear()
        messages.append({
            "role": "user",
            "content": (
                f"The user granted {extension} more steps "
                f"({override_max_steps} total). Focus on completing "
                f"the most important remaining work."
            ),
        })
        return False, override_max_steps

    def _tool_allowed(self, tool_name: str) -> bool:
        allowed = getattr(self, "allowed_tools", None)
        return allowed is None or tool_name in allowed

    def _get_available_tools(self) -> list[dict]:
        """Tool schemas for this run after mode and exact allowlist policy."""
        tools: list[dict] = []
        if self.tool_system:
            tools = [
                tool for tool in self.tool_system.get_openai_tools()
                if self._tool_allowed(tool.get("function", {}).get("name", ""))
            ]
        if self.question_handler is not None and self._tool_allowed("ask_user"):
            # Local import: keeps the tools package out of this module's
            # import graph (same pattern as _get_adapter's mesh import).
            from model_harness.tools.builtin import get_ask_user_openai_tool

            tools.append(get_ask_user_openai_tool())
        return tools

    def _get_tool_descriptions(self) -> str:
        """Formatted descriptions of the same tools exposed to the model."""
        if not self.tool_system:
            return "(no tools available)"
        try:
            registry = getattr(self.tool_system, "registry", None)
            if registry is None or not hasattr(registry, "descriptions"):
                # Stand-in tool systems without a real registry.
                tools = self._get_available_tools()
                if not tools:
                    return "(no tools available)"
                lines = []
                for t in tools:
                    fn = t.get("function", {})
                    lines.append(
                        f"  - {fn.get('name', 'unknown')}: "
                        f"{fn.get('description', '')}"
                    )
                return NL_JOIN.join(lines)
            if self.allowed_tools is None:
                # Preserve the registry's version-cached legacy block.
                base = registry.descriptions()
            else:
                lines = []
                for name in registry.tool_names():
                    if not self._tool_allowed(name):
                        continue
                    tool = registry.get(name)
                    if tool is not None:
                        lines.append(f"  - {name}: {tool.spec.description or ''}")
                base = NL_JOIN.join(lines)
            if self.question_handler is not None and self._tool_allowed("ask_user"):
                from model_harness.tools.builtin import (
                    get_ask_user_openai_tool,
                )
                fn = get_ask_user_openai_tool()["function"]
                base += f"{NL_JOIN}  - {fn['name']}: {fn['description']}"
            return base or "(no tools available)"
        except Exception as e:
            logger.debug("Failed to get tool descriptions: %s", e)
            return "(error loading tools)"

    # ──────────────────────────────────────────────────────────────
    # State management
    # ──────────────────────────────────────────────────────────────

    def _init_state(self, goal: str, agent_type: str = "base") -> AgentState:
        """Initialize agent state for a new run."""
        self.state = AgentState(goal=goal, agent_type=agent_type)
        self.state.mission = self._build_mission_contract(goal)
        return self.state

    @staticmethod
    def _is_debug_goal(goal: str) -> bool:
        """Whether the goal is a concrete failure investigation."""
        return bool(re.search(
            r"(?i)\b(error|bug|500|fail(?:ed|ing|ure)?|broken|exception|"
            r"traceback|not working|does not work)\b", goal or ""))

    def _build_mission_contract(self, goal: str) -> MissionContract:
        """Build the run's mission contract deterministically (no LLM call).

        "Light" heuristics, intentionally small and documented:
          - intent/objective are the goal verbatim;
          - constraints mirror the active mode policy's capability data
            (read-only-ness, scoped write dirs, approval requirement) —
            derived from POLICIES, not invented text;
          - verification criteria follow the mode: WRITE_TEST runs must
            pass a verification tool, WRITE_NO_TEST runs must satisfy the
            write guard, read-only runs must cite file:line evidence;
          - open_questions starts empty (the run may fill it when it hits
            ambiguity).

        self.mode is assigned in __init__, so it is always available here.
        """
        policy = POLICIES[self.mode]
        constraints: list[str] = []
        if policy.allowed_read_only_only:
            if policy.scoped_write_dirs:
                dirs = ", ".join(policy.scoped_write_dirs)
                constraints.append(
                    f"read-only mode: no writes outside scoped dirs ({dirs})"
                )
            else:
                constraints.append("read-only mode: no file writes")
        if policy.requires_approval_for_writes:
            constraints.append(
                "write/execute actions may require user approval"
            )
        if self._is_debug_goal(goal):
            verification = [
                "real failure reproduced with runtime evidence before broad recon",
                "root cause isolated to an implicated code path",
                "focused reproduction or relevant validation passes after the change",
                "verification tool (tests/validation) passes before FINAL_ANSWER",
            ]
        elif self.mode == AgentMode.WRITE_TEST:
            verification = [
                "verification tool (tests/validation) passes before "
                "FINAL_ANSWER"
            ]
        elif self.mode == AgentMode.WRITE_NO_TEST:
            verification = [
                "write guard satisfied: required files actually written"
            ]
        else:
            verification = ["findings cite file:line evidence"]
        return MissionContract(
            intent=goal,
            objective=goal,
            constraints=constraints,
            verification_criteria=verification,
            open_questions=[],
        )

    def serialize_state(self) -> Optional[str]:
        """Serialize current state to JSON (AC-3.8).

        Returns None if no state exists.
        """
        if self.state is None:
            return None
        return self.state.to_json()

    def restore_state(self, json_str: str) -> AgentState:
        """Restore agent state from JSON (AC-3.9).

        Raises:
            ValueError: If JSON is corrupted or invalid.
        """
        self.state = AgentState.from_json(json_str)
        return self.state

    # ──────────────────────────────────────────────────────────────
    # Model communication
    # ──────────────────────────────────────────────────────────────

    async def _think(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        model_id: Optional[str] = None,
    ) -> dict:
        """Send messages to the model and get a response.

        Uses the harness's provider mesh or direct adapter to query the model.
        Returns a dict with keys: content, tool_calls, token_usage.

        This is the core "think" action — it queries the AI model and
        parses the response for content and any tool calls.

        Args:
            messages: Chat messages array (system, user, assistant, tool).
            tools: Optional list of tools in OpenAI format for function calling.
            model_id: Override the model for this call.

        Returns:
            Dict with keys:
                - content: str (the model's text response)
                - tool_calls: list[dict] (parsed tool call requests)
                - token_usage: dict (prompt_tokens, completion_tokens, total_tokens)
        """
        active_model = model_id or self.model_id

        # Phase D: compact the conversation history in place when it
        # approaches the model's context window. Done here — the single
        # choke point used by ReAct/Reflective/Planning — and before the
        # system message is prepended, so the caller's list (which never
        # holds the system prompt) is mutated directly and stays compacted
        # across loop iterations.
        compaction_notice = await self._maybe_compact_messages(
            active_model, messages
        )

        # Build system message if not present (mode addendum included).
        # Run-context blocks (project rules, mission contract, dead-end
        # recall, memory recall, SkillDAG, skills catalog, domain context,
        # user preferences) are assembled by the prompt-section pipeline —
        # each a fail-open provider with its own token budget
        # (agents/prompt_sections.py).
        memory_notice: Optional[str] = None
        if messages and (
            messages[0].get("role") != "system" or self._system_stale
        ):
            self._system_stale = False
            ctx = RunContext(
                goal=self.state.goal if self.state else "",
                model_id=active_model,
                mode=self.mode,
                state=self.state,
                harness=self.harness,
                memory_recall_enabled=self.memory_recall_enabled,
                memory_recall_top_k=self.memory_recall_top_k,
                memory_recall_max_tokens=self.memory_recall_max_tokens,
                user_id=self.user_id,
                skills_catalog_enabled=self.skills_catalog_enabled,
                domain_context_enabled=self.domain_context_enabled,
            )
            system_content, _section_outcomes = (
                await self.prompt_sections.assemble(
                    self._system_prompt_with_mode(), ctx
                )
            )
            memory_notice = ctx.notices.get("memory")
            if messages and messages[0].get("role") == "system":
                # Mode escalated mid-run: replace the stale system message
                # in place so the rest of the history is preserved.
                messages[0]["content"] = system_content
            else:
                messages = [
                    {"role": "system", "content": system_content}
                ] + messages

        # Try to use the mesh's adapter directly for tool-calling support
        try:
            result = await self._query_with_tools(
                active_model, messages, tools
            )
        except Exception as e:
            if tools:
                # Never ask a tool-enabled agent to continue with no tools:
                # that produces confident "write is unavailable" narration
                # and guarantees the requested artifact cannot be created.
                raise ToolQueryError(str(e)) from e
            logger.warning("Tool-free query failed, using text fallback: %s", e)
            result = await self._query_fallback(active_model, messages, tools)
        if compaction_notice:
            # Surfaced on the step by the agent loops (step.notices) so the
            # step log / SSE stream can show it.
            result["compaction_notice"] = compaction_notice
        if memory_notice:
            # Likewise surfaced on the step ("recalled N memories").
            result["memory_notice"] = memory_notice
        return result

    async def _query_with_tools(
        self,
        model_id: str,
        messages: list[dict],
        tools: Optional[list[dict]],
    ) -> dict:
        """Query the model with tool-calling support via the adapter.

        Uses OpenAI-compatible chat.completions.create with tools param.

        Agent mode reaches the provider adapter directly (``_get_adapter``)
        rather than through ``ProviderMesh.query``, so the mesh's fallback chain
        never sees these calls at all. Cross-provider failover therefore has to
        live here too, or the mode that matters most is the one it does not
        cover.

        What must NOT change on a retry: the messages, the tools, and the
        structured request. ``_query_fallback`` (the tool-less degradation) is a
        different thing and is still the last resort after this chain.
        """
        chain = self._failover_chain(model_id, requires_tools=bool(tools))
        last_error: Optional[BaseException] = None

        for candidate in chain:
            try:
                return await self._chat_complete_structured(
                    candidate, messages, tools)
            except Exception as exc:  # noqa: BLE001 - classified below
                if candidate == chain[-1]:
                    raise
                retryable, failure = should_failover(exc)
                if not retryable:
                    # Our request or credential is wrong, or the answer was
                    # refused. A substitute changes none of that.
                    raise
                last_error = exc
                logger.warning(
                    "agent model %s failed (%s) — continuing on %s",
                    candidate, failure.kind, chain[chain.index(candidate) + 1],
                )
                self._record_failover(candidate, chain, failure)
        if last_error is not None:  # pragma: no cover - the loop always raises
            raise last_error
        return {"content": "", "tool_calls": [], "token_usage": {}}

    async def _chat_complete_structured(
        self,
        model_id: str,
        messages: list[dict],
        tools: Optional[list[dict]],
    ) -> dict:
        """One tool-aware completion against ``model_id``, with its own params.

        Per-model rather than hoisted out of the loop: temperature is a property
        of the model being called.

        ``thinking`` and ``reasoning_effort`` are forwarded unconditionally, as
        they always were — NOT pre-filtered against the substitute's declared
        capabilities. The adapter already validates them and retries once with
        the offending parameter stripped (``mesh/adapter.py``
        ``_classify_capability_400``), so a substitute that rejects them still
        answers; pre-filtering here would silently change the request shape for
        every model and drop a parameter the caller explicitly asked for.
        """
        adapter = self._get_adapter(model_id)

        # Large tool histories and reasoning models can exceed the 90 s
        # client default. Keep agent calls bounded, but allow them to finish.
        kwargs: dict[str, Any] = {"timeout": 180.0}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = (
                "required" if self._force_tool_choice else "auto"
            )
        if self.reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if self.thinking is not None:
            kwargs["thinking"] = self.thinking
        if getattr(self, "safety_check", False):
            kwargs["safety_check"] = True

        cfg = self.harness.registry.get(model_id)
        kwargs["temperature"] = getattr(cfg, "temperature", 0.2) if cfg else 0.2

        response = await adapter.chat_complete(messages=messages, **kwargs)

        return {
            "content": response.get("content", ""),
            "tool_calls": response.get("tool_calls", []),
            # Reasoning content from thinking models (Kimi/DeepSeek/MiniMax);
            # agents replay it on assistant history messages. Qwen 4's
            # encrypted reasoning stays separate from the display summary.
            "reasoning_content": response.get("reasoning_content"),
            "encrypted_content": response.get("encrypted_content"),
            "refusal": response.get("refusal"),
            "token_usage": response.get("token_usage", {}),
            "model_id": model_id,
        }

    def _failover_chain(self, model_id: str, *, requires_tools: bool) -> list[str]:
        """``[model_id, *substitutes]`` for an agent step.

        Fail-open: no chain, no table, no flag or any error → just the model the
        run asked for, exactly as before this feature existed.
        """
        try:
            from model_harness.mesh import failover as failover_policy
            from model_harness.mesh import substitutes as subs

            ctx = failover_policy.context_for_request(
                requires_tools=requires_tools)
            chain = subs.chain_for(model_id, registry=self.harness.registry,
                                   ctx=ctx)
        except Exception:
            logger.warning("agent failover chain unavailable for %s", model_id,
                           exc_info=True)
            return [model_id]
        if chain:
            logger.info("agent failover chain for %s: %s", model_id,
                        subs.describe(chain))
        return [model_id] + [c.model_id for c in chain]

    def _record_failover(self, failed: str, chain: list[str],
                         failure: Any) -> None:
        """Record the substitution where the SSE layer and run history can see
        it. A silent model switch is the outcome customers forgive least."""
        try:
            index = chain.index(failed)
            served_by = chain[index + 1] if index + 1 < len(chain) else ""
        except ValueError:  # pragma: no cover - defensive
            served_by = ""
        self.last_failover = {
            "from": failed,
            "to": served_by,
            "kind": getattr(failure, "kind", ""),
            "reason": (f"'{failed}' stopped answering "
                       f"({getattr(failure, 'kind', 'failure')}) — continuing"
                       f" on {served_by}"),
        }
        from model_harness.core import activity
        activity.emit(
            "llm_retry", model=served_by,
            reason=f"failover from {failed} ({getattr(failure, 'kind', 'failure')})",
            failed_model=failed,
        )
        # The model that ACTUALLY served this step. Cost attribution reads it:
        # charging a run at the requested model's rates when a substitute did
        # the work misreports the spend, and on a capped tier the cap is
        # enforced against that number — so an undercount is money we are
        # spending without seeing it.
        self.serving_model = served_by or failed
        # Feed the circuit breaker: agent traffic never passes through the mesh,
        # so without this the breaker is blind to the failures that matter most
        # and can never learn that a provider is down.
        try:
            mesh = getattr(self.harness, "provider_mesh", None)
            if mesh is not None:
                mesh.health_checker.record_failure(failed)
        except Exception:  # pragma: no cover - defensive
            pass


    async def _query_fallback(
        self,
        model_id: str,
        messages: list[dict],
        tools: Optional[list[dict]],
    ) -> dict:
        """Fallback query method using harness streaming.

        This doesn't support native tool-calling but can still produce text.

        It follows the same substitute chain as ``_query_with_tools``: without
        that, a failed chain would land here, re-ask the model that just died,
        and quietly undo the failover that had already been decided — the
        customer would get an error from the endpoint we had just routed away
        from.
        """
        # Build a prompt from messages
        prompt_parts = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                prompt_parts.append(f"[SYSTEM]: {content}")
            elif role == "assistant":
                prompt_parts.append(f"[ASSISTANT]: {content}")
            elif role == "tool":
                prompt_parts.append(f"[TOOL RESULT]: {content}")
            else:
                prompt_parts.append(content)

        prompt = "\n\n".join(prompt_parts)

        chain = self._failover_chain(model_id, requires_tools=False)
        chunks: list[str] = []
        for candidate in chain:
            chunks = []
            try:
                async for chunk in self.harness.query_stream(
                    prompt,
                    model_id=candidate,
                ):
                    chunks.append(chunk)
                break
            except Exception as exc:  # noqa: BLE001 - classified below
                if candidate == chain[-1]:
                    raise
                retryable, failure = should_failover(exc)
                if not retryable:
                    raise
                logger.warning(
                    "agent streaming fallback: %s failed (%s) — trying %s",
                    candidate, failure.kind, chain[chain.index(candidate) + 1],
                )
                self._record_failover(candidate, chain, failure)

        full_text = "".join(chunks)
        prompt_tok = estimate_tokens(prompt)
        completion_tok = estimate_tokens(full_text)

        return {
            "content": full_text,
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": prompt_tok,
                "completion_tokens": completion_tok,
                "total_tokens": prompt_tok + completion_tok,
            },
        }

    def _get_adapter(self, model_id: str) -> Any:
        """Get the adapter for a model, creating one if needed.

        Looks for an existing adapter in the mesh, or creates a new one.
        While per-user BYOK key overrides are active the mesh cache is
        bypassed so one user's key never leaks via a cached client.
        """
        from model_harness.core import user_keys

        # Check if the mesh has an adapter
        if not user_keys.user_key_overrides_active():
            if hasattr(self.harness, "provider_mesh") and self.harness.provider_mesh:
                mesh = self.harness.provider_mesh
                if model_id in mesh._adapters:
                    return mesh._adapters[model_id]

        # Create adapter directly from config
        from model_harness.mesh.adapter import OpenAIAdapter

        cfg = self.harness.registry.get(model_id)
        if cfg is None:
            raise ValueError(f"Unknown model: {model_id}")

        adapter = OpenAIAdapter(cfg)
        return adapter

    # ──────────────────────────────────────────────────────────────
    # Context compaction (Phase D)
    # ──────────────────────────────────────────────────────────────

    def _model_max_context(self, model_id: Optional[str]) -> int:
        """Context window of the model in use; 0 when unknown.

        Reads ``ModelCapabilities.max_context_window`` (exposed on
        ProviderConfig) from the harness registry. Unknown model or window
        → 0, which disables compaction.
        """
        registry = getattr(self.harness, "registry", None)
        if registry is None or not model_id:
            return 0
        cfg = registry.get(model_id)
        if cfg is None:
            return 0
        return int(getattr(cfg, "max_context_window", 0) or 0)

    def _resolve_compaction_model_id(self) -> Optional[str]:
        """Model used to summarize compacted history.

        An explicit ``compaction_model_id`` wins; otherwise the cheapest
        configured chat model (by combined per-1K token cost) is used.
        Returns None when no registry is available — compaction then falls
        back to deterministic truncation.
        """
        if self.compaction_model_id:
            return self.compaction_model_id
        registry = getattr(self.harness, "registry", None)
        if not registry:
            return None
        try:
            configs = list(registry.values())
        except AttributeError:
            return None
        if not configs:
            return None
        cheapest = min(
            configs,
            key=lambda c: getattr(c, "cost_per_1k_input", 0.0)
            + getattr(c, "cost_per_1k_output", 0.0),
        )
        return getattr(cheapest, "model_id", None)

    async def _summarize_transcript(self, transcript: str) -> Optional[str]:
        """Summarize a conversation transcript with the compaction model.

        Prompt style follows ``LTMStore._summarize``. Returns None on any
        failure so the caller falls back to deterministic truncation.
        """
        from model_harness.agents.compaction import SUMMARY_PROMPT

        model_id = self._resolve_compaction_model_id()
        if not model_id:
            return None
        try:
            adapter = self._get_adapter(model_id)
            response = await adapter.chat_complete(
                messages=[
                    {
                        "role": "system",
                        "content": "You are a precise summarizer.",
                    },
                    {
                        "role": "user",
                        "content": SUMMARY_PROMPT.format(transcript=transcript),
                    },
                ],
                temperature=0.3,
            )
            content = (response.get("content") or "").strip()
            return content or None
        except Exception as e:
            logger.warning("Compaction summarization failed: %s", e)
            return None

    async def _maybe_compact_messages(
        self,
        model_id: Optional[str],
        messages: list[dict],
    ) -> Optional[str]:
        """Compact ``messages`` in place when over the threshold.

        Returns a human-readable notice ("context compacted (X → Y
        tokens)") when compaction happened, else None. The notice is
        attached to the think result and surfaced on the agent step.
        """
        if not self.compaction_enabled or not messages:
            return None
        max_context = self._model_max_context(model_id)
        if max_context <= 0:
            return None  # unknown window → no compaction

        from model_harness.agents.compaction import maybe_compact

        result = await maybe_compact(
            messages,
            max_context,
            threshold=self.compaction_threshold,
            keep_recent=self.compaction_keep_recent,
            summarize=self._summarize_transcript,
        )
        if not result.compacted:
            return None

        messages[:] = result.messages
        notice = (
            f"Context compacted ({result.before_tokens} → "
            f"{result.after_tokens} tokens, {result.removed_messages} "
            f"messages, method={result.method})"
        )
        logger.info(notice)
        # Record on the run state for the step log / audit trail.
        if self.state is not None:
            self.state.context.setdefault("compactions", []).append({
                "before_tokens": result.before_tokens,
                "after_tokens": result.after_tokens,
                "removed_messages": result.removed_messages,
                "method": result.method,
            })
        return notice

    # ──────────────────────────────────────────────────────────────
    # Episodic memory (recall at run start, episode at run end)
    # ──────────────────────────────────────────────────────────────

    def _get_memory_system(self) -> Any:
        """The harness's plugged-in memory system, or None.

        ``factory._wire_memory`` assigns a ``MemorySystems`` facade to
        ``harness.memory_systems``; tests may plug in a bare
        ``MemoryManager`` or a fake with the same public methods.
        """
        return getattr(self.harness, "memory_systems", None)

    def _build_episode_content(self, success: bool) -> tuple[str, float, dict]:
        """Build the deterministic episode payload for a finished run.

        No LLM call: the summary is derived from the run state (goal, final
        output, errors, tools used). Returns (content, importance, metadata).
        """
        state = self.state
        assert state is not None  # callers guard on this
        outcome = "success" if success else "failure"
        final_output = (state.get_final_output() or "").strip()
        errors = [s.error for s in state.steps if s.error]
        tools_used = sorted({s.action for s in state.steps if s.action})

        # Key lessons, deterministically derived.
        lessons: list[str] = []
        if errors:
            lessons.append(
                "Errors encountered: " + "; ".join(dict.fromkeys(errors))[:400]
            )
        if tools_used:
            lessons.append("Tools used: " + ", ".join(tools_used))
        if success and not errors:
            lessons.append(
                f"Completed without errors in {state.last_completed_step} steps."
            )
        elif not success and not errors:
            lessons.append("Failed without a recorded tool error.")

        lines = [
            f"Agent episode ({state.agent_type}, run {state.agent_id})",
            f"Goal: {state.goal}",
            f"Outcome: {outcome}.",
        ]
        if final_output:
            lines.append(f"Result: {final_output[:400]}")
        lines.extend(f"Lesson: {lesson}" for lesson in lessons)
        content = "\n".join(lines)

        # Failures are the most valuable episodes to recall later; both sit
        # at/above the default LTM promotion threshold (0.7) so episodes are
        # recallable across sessions.
        importance = 0.7 if success else 0.8
        metadata = {
            "type": "agent_episode",
            "goal": state.goal,
            "success": success,
            "agent_type": state.agent_type,
            "steps": len(state.steps),
            "total_tokens": state.total_tokens,
        }
        return content, importance, metadata

    # Stop reasons that count as a dead end even when status is COMPLETED
    # (blocked runs complete cleanly but decline completion). max_steps is
    # resumable via Continue — still recorded; the verdict field carries
    # the nuance.
    _DEAD_END_STOP_REASONS = {"blocked", "failed", "max_steps", "degenerate_loop"}

    def _record_dead_end(self) -> None:
        """Append the run to the per-workspace dead-end log (fail-open).

        Called at the start of ``_finalize_run_memory`` — i.e. at every
        terminal point — and gated by ``state.context["dead_end_recorded"]``
        so multiple terminal paths record at most once. Only runs that
        ended NOT successfully (status FAILED, or stop_reason in
        _DEAD_END_STOP_REASONS) are recorded; never raises.
        """
        state = self.state
        if state is None or state.context.get("dead_end_recorded"):
            return
        if (
            state.status != AgentStatus.FAILED
            and state.stop_reason not in self._DEAD_END_STOP_REASONS
        ):
            return
        try:
            from model_harness.agents.deadends import record_dead_end

            content, _importance, _metadata = self._build_episode_content(
                success=False
            )
            errors = "; ".join(
                dict.fromkeys(s.error for s in state.steps if s.error)
            )
            record = record_dead_end(
                goal=state.goal,
                approach=content,
                verdict=state.stop_reason or state.status.value,
                errors=errors,
            )
            if record is not None:
                state.context["dead_end_recorded"] = True
        except Exception as e:
            logger.warning("Dead-end record failed (non-fatal): %s", e)

    async def _finalize_run_memory(self) -> None:
        """Persist an outcome episode for the finished run (fail-open).

        Called by the agent loops at every terminal point (success AND
        failure). Reads the outcome from ``state.status``. Records the
        episode under ``state.context["memory_episode"]`` (like compactions)
        and never raises — a memory failure is a logged warning only.
        """
        # Dead-end log first: independent of the memory system and of
        # memory_write_enabled — an unrecorded failure is lost signal even
        # when episodic memory is disabled. Fail-open; records once.
        self._record_dead_end()
        if not self.memory_write_enabled or self.state is None:
            return
        if self.state.context.get("memory_episode"):
            return  # already recorded (multiple terminal paths)
        success = self.state.status == AgentStatus.COMPLETED
        record: dict = {"success": success, "written": False}
        self.state.context["memory_episode"] = record

        memory = self._get_memory_system()
        if memory is None:
            return
        content, importance, metadata = self._build_episode_content(success)
        # Verification-gated admission: episodes backed by at least one
        # successful tool observation are committed (immediately
        # retrievable); pure-prose episodes become candidates — stored but
        # invisible to recall until committed via POST /api/memory/commit.
        admission = (
            ADMISSION_COMMITTED
            if self._has_tool_evidence()
            else ADMISSION_CANDIDATE
        )
        record["admission"] = admission
        try:
            # Prefer the MemorySystems facade API (store); fall back to the
            # bare MemoryManager API (remember).
            if hasattr(memory, "store"):
                item_id = await memory.store(
                    content,
                    importance=importance,
                    agent_id=self.state.agent_id,
                    metadata=metadata,
                    admission=admission,
                )
            else:
                item_id = await memory.remember(
                    content=content,
                    importance=importance,
                    agent_id=self.state.agent_id,
                    metadata=metadata,
                    admission=admission,
                )
            record["written"] = True
            record["item_id"] = item_id
            logger.info(
                "Recorded agent episode (success=%s) as memory %s",
                success,
                item_id,
            )
        except Exception as e:
            logger.warning("Memory episode write failed (non-fatal): %s", e)
            record["error"] = f"{type(e).__name__}: {e}"

    # ──────────────────────────────────────────────────────────────
    # Tool execution
    # ──────────────────────────────────────────────────────────────

    async def _execute_tool_call(
        self,
        tool_name: str,
        arguments: dict,
    ) -> tuple[bool, Any, Optional[str]]:
        """Execute a tool call via the Phase 2 ToolSystem.

        Returns:
            Tuple of (success, output, error_message).
        """
        if not self._tool_allowed(tool_name):
            return False, None, f"Tool '{tool_name}' is not allowed for this run"
        raw_error = _raw_argument_error(tool_name, arguments)
        if raw_error:
            return False, None, raw_error
        if not isinstance(arguments, dict):
            return False, None, (
                f"Tool arguments for '{tool_name}' must be a JSON object; "
                "the tool was not run."
            )
        reserved = _RESERVED_EXECUTOR_CONTROLS.intersection(arguments)
        if reserved:
            return False, None, (
                f"Tool '{tool_name}' rejected reserved executor controls: "
                + ", ".join(sorted(reserved))
            )
        if not self.tool_system:
            return False, None, "No tool system available"

        # `ask_user` never touches the ToolSystem — it is routed through
        # the question handler (the web layer turns that into an SSE
        # question event and waits for the user's answer).
        if tool_name == "ask_user":
            return await self._handle_ask_user(arguments)

        if (tool_name == "live_login_and_fetch"
                and self.question_handler is not None
                and not arguments.get("credentials_file")
                and not (arguments.get("username") and arguments.get("password"))):
            answer = await self.question_handler(
                "Enter login credentials as username:password, or a "
                "workspace credentials file path (JSON/key=value).", [], False)
            if not answer:
                return False, None, "Login credentials were not provided"
            arguments = dict(arguments)
            answer = str(answer).strip()
            if answer.lower().endswith((".json", ".txt", ".cfg")):
                arguments["credentials_file"] = answer
            elif ":" in answer:
                arguments["username"], arguments["password"] = answer.split(":", 1)
            else:
                return False, None, "Expected username:password or a credentials file"

        # Pre-tool gate (e.g. bandwidth): refuse the tool with a clear
        # message before it runs anything heavy.
        if self.tool_gate_handler is not None:
            try:
                allowed, gate_message = await self.tool_gate_handler(tool_name)
            except Exception:
                allowed, gate_message = True, ""
            if not allowed:
                return False, None, gate_message or f"Tool '{tool_name}' blocked"

        try:
            # Pass confirm=auto_confirm_tools so tools that declare
            # requires_confirmation (write_file, execute_python) run without
            # blocking when the caller has opted in (interactive contexts).
            # Without this, such tools raise ConfirmationRequiredError and
            # the agent fails after exhausting retries. Only pass `confirm`
            # when the tool system's execute_tool declares it as an explicit
            # parameter — the real ToolSystem does; mock/stand-in systems
            # may accept **kwargs but dispatch to lambdas that don't, and
            # those failures get swallowed into result.error (not raised),
            # so exception-based retry can't catch them.
            production_controls = {}
            if self.production_confirmation_handler is not None:
                for param, value in (
                    ("principal", getattr(self, "principal", "")),
                    ("session_id", getattr(self, "session_id", None)),
                    ("run_id", getattr(self, "run_id", "")),
                ):
                    if self._execute_tool_accepts(param):
                        production_controls[param] = value
            call_kwargs = dict(arguments)
            call_kwargs.update(production_controls)
            if self.auto_confirm_tools and self._execute_tool_accepts("confirm"):
                call_kwargs["confirm"] = True
            # Same explicit-parameter rule for the agent mode: the real
            # ToolSystem declares `mode`; mocks that don't are left alone
            # (they perform no mode enforcement anyway).
            if self._execute_tool_accepts("mode"):
                call_kwargs["mode"] = self.mode
            # Subagent seam (S3.2): expose this agent as the parent
            # context while its tool call is in flight, so the `task`
            # tool can enforce depth/mode/budget guards against the
            # actual caller. ContextVar - copied into the executor's
            # thread pool, isolated across concurrent runs.
            from model_harness.agents.subagent import current_parent_agent

            parent_token = current_parent_agent.set(self)
            try:
                result = await self.tool_system.execute_tool(
                    tool_name, **call_kwargs
                )
            finally:
                current_parent_agent.reset(parent_token)
            # Production has its own human-approval protocol and opaque grant
            # transport. The grant is never copied into arguments, observations,
            # step state, or logs, and this branch never calls the ordinary
            # confirmation handler (including when global auto-approve is on).
            if (
                not result.success
                and getattr(result, "production_confirmation_required", False)
            ):
                if self.production_confirmation_handler is None:
                    return False, None, result.error or "Production approval required"
                try:
                    grant = await self.production_confirmation_handler(
                        tool_name, arguments
                    )
                except Exception:
                    grant = None
                if not grant:
                    return False, None, f"Production operation '{tool_name}' was not approved"
                if not self._tool_allowed(tool_name):
                    return False, None, f"Tool '{tool_name}' is not allowed for this run"
                required_controls = (
                    "confirm", "production_grant", "principal", "session_id", "run_id"
                )
                if not all(self._execute_tool_accepts(name) for name in required_controls):
                    return False, None, "Production grant transport is unavailable"
                retry_kwargs = dict(arguments)
                retry_kwargs.update(production_controls)
                retry_kwargs["confirm"] = True
                retry_kwargs["production_grant"] = grant
                if self._execute_tool_accepts("production"):
                    retry_kwargs["production"] = True
                if self._execute_tool_accepts("mode"):
                    retry_kwargs["mode"] = self.mode
                parent_token = current_parent_agent.set(self)
                try:
                    result = await self.tool_system.execute_tool(
                        tool_name, **retry_kwargs
                    )
                finally:
                    current_parent_agent.reset(parent_token)
            # Confirmation-gated tool blocked and a confirmation handler is
            # installed (interactive contexts): ask the user, then either
            # re-execute confirmed or report the denial as the observation.
            if (
                not result.success
                and getattr(result, "confirmed", True) is False
                and self.confirmation_handler is not None
            ):
                approved = await self.confirmation_handler(tool_name, arguments)
                if approved:
                    if not self._tool_allowed(tool_name):
                        return False, None, f"Tool '{tool_name}' is not allowed for this run"
                    retry_kwargs = dict(arguments)
                    retry_kwargs["confirm"] = True
                    if self._execute_tool_accepts("mode"):
                        retry_kwargs["mode"] = self.mode
                    result = await self.tool_system.execute_tool(
                        tool_name, **retry_kwargs
                    )
                else:
                    return False, None, f"User denied '{tool_name}'"
            # Mode-gate escalation (Phase 2, 2026-09-03): the tool was
            # blocked by the active mode's read-only policy and the executor
            # computed a minimal mode that would allow it. When an escalation
            # handler is installed (interactive contexts), ask the user once
            # per (from, to) transition per run. Approval switches the mode
            # and re-executes the tool under it; denial/timeout keeps the
            # block reason as the observation so the model adapts.
            if (
                not result.success
                and getattr(result, "blocked_by_mode", None)
                and getattr(result, "escalation_target", None)
                and self.mode_escalation_handler is not None
            ):
                from_mode = getattr(result, "blocked_by_mode")
                to_mode = getattr(result, "escalation_target")
                transition = (from_mode, to_mode)
                if transition not in self._escalation_asked:
                    self._escalation_asked.add(transition)
                    new_mode = await self.mode_escalation_handler(
                        self.mode, to_mode, tool_name, result.error,
                    )
                    if new_mode is not None and new_mode != self.mode:
                        self.mode = new_mode
                        # The next THINK call must rebuild the system message
                        # so the new mode's policy addendum replaces the old.
                        self._system_stale = True
                        if not self._tool_allowed(tool_name):
                            return False, None, f"Tool '{tool_name}' is not allowed for this run"
                        retry_kwargs = dict(arguments)
                        if self.auto_confirm_tools and self._execute_tool_accepts("confirm"):
                            retry_kwargs["confirm"] = True
                        if self._execute_tool_accepts("mode"):
                            retry_kwargs["mode"] = self.mode
                        result = await self.tool_system.execute_tool(
                            tool_name, **retry_kwargs
                        )
            if result.success:
                return True, result.output, None
            else:
                return False, None, result.error or "Tool execution failed"
        except Exception as e:
            return False, None, f"{type(e).__name__}: {e}"

    async def _handle_ask_user(
        self,
        arguments: dict,
    ) -> tuple[bool, Any, Optional[str]]:
        """Route the ``ask_user`` tool to the question handler.

        The handler is installed by the caller (web layer); without one
        (headless runs) the tool reports itself unavailable so the agent
        can continue without user input.
        """
        if self.question_handler is None:
            return (
                False,
                None,
                "ask_user is not available in this context "
                "(no question handler installed)",
            )
        question = str(arguments.get("question", ""))
        choices = arguments.get("choices")
        multi = bool(arguments.get("multi", False))
        answer = await self.question_handler(question, choices, multi)
        if answer is None:
            return False, None, "User did not answer (timeout or dismissed)"
        return True, answer, None

    def _execute_tool_accepts(self, param: str) -> bool:
        """Return True iff execute_tool declares an explicit ``param``.

        The real ToolSystem.execute_tool declares ``confirm`` and ``mode``
        as named parameters. We require them explicitly (not via **kwargs),
        because a ``**kwargs``-accepting stand-in may forward unknown kwargs
        to an inner lambda that rejects them — and that inner TypeError gets
        swallowed into a failed result rather than raised, so it can't be
        caught by retry logic.
        """
        if self.tool_system is None:
            return False
        try:
            sig = inspect.signature(self.tool_system.execute_tool)
        except (ValueError, TypeError):
            return False
        parameter = sig.parameters.get(param)
        return parameter is not None and parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )

    def _execute_tool_accepts_confirm(self) -> bool:
        """Backward-compatible alias for ``_execute_tool_accepts("confirm")``."""
        return self._execute_tool_accepts("confirm")

    def _parse_tool_calls(self, tool_calls_raw: list[dict]) -> list[dict]:
        """Parse raw tool calls from model response into standard format.

        Handles various formats from different providers:
            OpenAI format: [{"id": ..., "function": {"name": ..., "arguments": "..."}, "type": "function"}]
        """
        parsed = []
        for tc in tool_calls_raw:
            fn = tc.get("function", {})
            name = fn.get("name", tc.get("name", ""))
            args_str = fn.get("arguments", tc.get("arguments", "{}"))

            if isinstance(args_str, str):
                args = _parse_tool_arguments(args_str)
            elif isinstance(args_str, dict):
                args = args_str
            else:
                args = {"_raw": repr(args_str)}

            parsed.append({
                "id": tc.get("id", ""),
                "name": name,
                "arguments": args,
            })
        return parsed

    def _format_tool_calls_for_history(self, step: AgentStep) -> Optional[list[dict]]:
        """Format a step's tool call for conversation history.

        Returns OpenAI-format tool_calls or None.
        """
        if not step.action:
            return None
        return [{
            "id": (getattr(step, "tool_call_id", None)
                   or f"call_{getattr(self, 'tool_call_offset', 0) + step.step_number}"),
            "type": "function",
            "function": {
                "name": step.action,
                "arguments": json.dumps(step.action_input or {}, ensure_ascii=False),
            },
        }]

    # ──────────────────────────────────────────────────────────────
    # Budget tracking
    # ──────────────────────────────────────────────────────────────

    def _check_budget(self, token_usage: dict) -> bool:
        """Check if token budget is exceeded (AC-3.17).

        Returns:
            True if budget is exceeded.
        """
        if self.max_token_budget <= 0:
            return False
        if self.state:
            total = self.state.total_tokens + token_usage.get("total_tokens", 0)
            return total > self.max_token_budget
        return False

    def _estimate_cost(self, token_usage: dict, model_id: str) -> float:
        """Estimate cost for a step (AC-3.19).

        Uses the model config's cost per 1K tokens.
        """
        cfg = self.harness.registry.get(model_id)
        if not cfg:
            return 0.0

        prompt_tokens = token_usage.get("prompt_tokens", 0)
        completion_tokens = token_usage.get("completion_tokens", 0)
        cached = token_usage.get("cached_tokens", 0) or token_usage.get(
            "prompt_cache_hit_tokens", 0
        ) or 0
        cached = min(cached, prompt_tokens)
        ratio = getattr(cfg, "cache_price_ratio", 1.0)
        effective_prompt = (prompt_tokens - cached) + cached * ratio

        cost = (
            (effective_prompt / 1000.0) * cfg.cost_per_1k_input
            + (completion_tokens / 1000.0) * cfg.cost_per_1k_output
        )
        return round(cost, 6)

    # ──────────────────────────────────────────────────────────────
    # Result aggregation
    # ──────────────────────────────────────────────────────────────

    def _build_run_result(
        self,
        steps: list[AgentStep],
        elapsed_ms: float,
        model_id: str,
    ) -> AgentRunResult:
        """Build an AgentRunResult from collected steps."""
        total_tokens = sum(s.token_usage.get("total_tokens", 0) for s in steps)
        total_cost = sum(
            self._estimate_cost(s.token_usage, model_id) for s in steps
        )

        # Determine final output
        output = ""
        status = AgentStatus.FAILED
        for step in reversed(steps):
            if step.output:
                output = step.output
                status = step.status
                break

        # Collect tool calls
        tool_calls = [
            {
                "step": s.step_number,
                "tool": s.action,
                "input": s.action_input,
                "observation": s.observation,
            }
            for s in steps
            if s.action
        ]

        return AgentRunResult(
            agent_id=self.state.agent_id if self.state else "",
            goal=self.state.goal if self.state else "",
            output=output,
            status=status,
            steps=steps,
            total_tokens=total_tokens,
            total_duration_ms=elapsed_ms,
            cost_usd=total_cost,
            model_used=model_id,
            tool_calls_made=tool_calls,
            state=self.state,
        )
