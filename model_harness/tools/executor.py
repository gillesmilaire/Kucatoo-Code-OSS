"""
Tool Executor — sandboxed execution engine with timeouts, resource limits,
argument validation, rate limiting, and confirmation gating.
"""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

import model_harness.tools.production as production_security
from model_harness.agents.modes import AgentMode, POLICIES
from model_harness.tools.dtos import (
    PathTraversalError,
    RateLimitState,
    Tool,
    ToolExecutionResult,
    ToolValidationError,
)
from model_harness.tools.ported import common as _ported_common

logger = logging.getLogger(__name__)

# Argument names that carry workspace file/directory paths. Used by the
# scoped-write gate (read-only modes with ``scoped_write_dirs``) to decide
# whether a non-read-only tool call stays inside the allowed directories.
_PATH_ARG_NAMES = (
    "filepath",
    "file_path",
    "path",
    "destination",
    "source",
    "directory",
    "dir",
    "folder",
    "output_path",
    "output_dir",
)

# Non-read-only tools the scoped-write gate MAY permit inside a read-only
# mode. Membership is by design conservative: every tool here writes through
# an argument named in ``_PATH_ARG_NAMES`` and writes ONLY to the path(s)
# the caller supplies, so checking those arguments is sufficient to confine
# the write to a scoped directory. Tools not on this list either write to a
# fixed location outside the caller's control (snapshot_file → .versions/,
# generate_image → images/, git_* mutations) or have no path argument at all
# (execute_python, run_command, run_tests, …) — all of those stay fully
# blocked in read-only modes, even with a path argument present.
_SCOPED_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        # builtin (builtin.py)
        "write_file",
        # fileops.py
        "append_to_file",
        "insert_lines",
        "replace_in_file",
        "move_file",
        "copy_file",
        # editing.py (content-changing tools; compare_file_content is already
        # read_only=True so it never reaches this gate)
        "apply_diff",
        "edit_file_line",
        "remove_line_range",
    }
)


class ToolExecutor:
    """Executes tools with sandboxing, timeouts, and resource limits.

    Args:
        max_workers: Thread-pool size for synchronous tool execution.
        max_memory_mb: Memory ceiling for a single tool execution.
            Enforced best-effort via :mod:`tracemalloc` (works on all
            platforms, including Windows): the peak Python allocation
            during the call is measured and the result is failed if it
            exceeds the cap. Caveats: tracemalloc is process-wide, so
            allocations from concurrent threads are attributed to the
            running call, and native (non-Python) memory is not tracked.
            Set to 0 to disable the watch (and its runtime overhead).
        policy_hook: Optional callable ``(tool, arguments) -> Optional[str]``
            consulted after the mode gate and before the confirmation gate;
            a non-empty return value vetoes the call. Exceptions fail open.
        production_ops_enabled: Explicit test/deployment override. None reads
            ``PRODUCTION_OPS_ENABLED``, which defaults to False.
        production_grant_manager: Independent exact-grant registry; ordinary
            confirmation state is never accepted as a substitute.
    """

    def __init__(
        self,
        max_workers: int = 4,
        max_memory_mb: int = 512,
        policy_hook: Optional[Any] = None,
        production_ops_enabled: Optional[bool] = None,
        production_grant_manager: Any = None,
    ) -> None:
        self._thread_pool = ThreadPoolExecutor(max_workers=max_workers)
        self._max_memory_mb = max_memory_mb
        self._policy_hook = policy_hook
        self._production_ops_enabled = production_ops_enabled
        self._production_grants = (
            production_grant_manager or production_security.production_grants
        )
        self._tracemalloc_owned = False
        # tool_name → RateLimitState
        self._rate_limits: dict[str, RateLimitState] = {}

    async def execute(
        self,
        tool: Tool,
        arguments: dict,
        *,
        confirm: bool = False,
        mode: Optional[AgentMode] = None,
        production: bool = False,
        production_grant: Optional[str] = None,
        principal: str = "",
        session_id: Optional[str] = None,
        run_id: str = "",
    ) -> ToolExecutionResult:
        """Execute a tool with the given arguments.

        Args:
            tool: The Tool to execute.
            arguments: Keyword arguments for the tool function.
            confirm: If True, auto-confirm tools requiring confirmation.
            mode: Active agent mode, if any. In read-only modes (EXPLORE,
                PLAN) tools whose spec is not ``read_only`` are rejected
                with a structured error result — with one exception: when
                the mode policy sets ``scoped_write_dirs`` (e.g.
                ``docs/explore`` in EXPLORE, ``docs/plan`` in PLAN), a
                vetted write tool (``write_file`` and friends — see
                ``_SCOPED_WRITE_TOOLS``) is allowed to run only if every
                path it writes through resolves inside one of those
                directories. WRITE_TEST and WRITE_NO_TEST (and None, for
                non-agent callers) apply no mode restriction.

        Returns:
            ToolExecutionResult with output or error details.

        Raises:
            PathTraversalError: If a tool attempts to escape the workspace
                boundary — this is a **security error** that must propagate.
        """
        result = ToolExecutionResult(tool_name=tool.spec.name)

        # ── Independent production grant gate ────────────────────
        # Production detection precedes the ordinary read-only mode gate.
        # ``confirm`` is deliberately irrelevant here: neither global agent
        # auto-approval nor SkillExecutor's confirm=True can satisfy this
        # separate, exact, one-time grant check.
        production_required = (
            production
            or bool(getattr(tool.spec, "production", False))
            or bool(getattr(tool.spec, "production_required", False))
            or "production" in tool.tags
        )
        if production_required:
            enabled = self._production_ops_enabled
            if enabled is None:
                enabled = production_security.production_ops_enabled()
            granted = bool(enabled and production_grant)
            if granted:
                granted = self._production_grants.consume(
                    production_grant,
                    principal=principal,
                    session_id=session_id,
                    run_id=run_id,
                    operation=tool.spec.name,
                    arguments=arguments,
                )
            if not granted:
                result.error = "A valid exact production grant is required"
                result.production_confirmation_required = True
                logger.warning(
                    "Production tool '%s' blocked without an exact grant",
                    tool.spec.name,
                )
                return result

        # ── Mode gate (read-only modes) ─────────────────────────
        # Only production execution and the explicit planning tag bypass this
        # ORDINARY gate. Execution remains subject to the exact grant above;
        # planning has no grant or ordinary-confirmation bypass. Generic writes
        # and other untagged non-read-only tools remain blocked.
        # In read-only modes (EXPLORE, PLAN) write/execute tools are otherwise
        # blocked — UNLESS the policy carves out ``scoped_write_dirs``: then
        # a vetted write tool (see ``_SCOPED_WRITE_TOOLS``) is allowed to
        # run when every path it writes through resolves inside one of
        # those directories. The gate deliberately stays conservative:
        # any tool it doesn't recognize, or whose write target isn't the
        # supplied path, is rejected outright.
        production_planning = "production_ops_plan" in tool.tags
        if mode is not None and not production_required and not production_planning:
            policy = POLICIES.get(mode)
            scoped_veto = self._readonly_mode_blocker(
                tool, arguments, mode, policy
            )
            if scoped_veto is not None:
                result.error = scoped_veto
                result.blocked_by_mode = mode.value
                result.escalation_target = self._minimal_escalation(
                    tool, arguments, mode
                )
                logger.info(
                    "Tool '%s' blocked by %s mode (read-only).",
                    tool.spec.name, mode.value,
                )
                return result

        # ── Policy gate (content-compliance guards) ─────────────
        if self._policy_hook is not None:
            try:
                veto = self._policy_hook(tool, arguments)
            except Exception:
                veto = None  # fail-open: a guard bug must never block work
                logger.warning("policy hook raised; failing open", exc_info=True)
            if veto:
                result.error = f"Policy veto: {veto}"
                logger.info("Tool '%s' vetoed by policy: %s", tool.spec.name, veto)
                return result

        # ── Confirmation gate ───────────────────────────────────
        if tool.requires_confirmation and not confirm:
            result.error = "Confirmation required"
            result.confirmed = False
            logger.info(
                "Tool '%s' requires confirmation — paused.",
                tool.spec.name,
            )
            return result

        # ── Rate-limit gate ─────────────────────────────────────
        if tool.rate_limit_rpm > 0:
            allowed, retry_after = self._check_rate_limit(tool)
            if not allowed:
                result.error = (
                    f"Rate limit exceeded for tool '{tool.spec.name}'. "
                    f"Retry after {retry_after:.1f}s"
                )
                logger.warning(
                    "Tool '%s' rate-limited — retry after %.1fs",
                    tool.spec.name, retry_after,
                )
                return result

        start = time.monotonic()
        watch_memory = self._max_memory_mb > 0
        if watch_memory:
            self._begin_memory_watch()

        try:
            # ── Validate arguments ──────────────────────────
            self._validate_arguments(tool.spec, arguments)

            # ── Execute with timeout ────────────────────────
            if tool.is_async:
                output = await asyncio.wait_for(
                    tool.fn(**arguments),
                    timeout=tool.timeout_sec,
                )
            else:
                loop = asyncio.get_event_loop()
                # Sync tools run on a raw ThreadPoolExecutor — contextvars
                # (e.g. the guest-scoped workspace root) do not cross the
                # boundary by default, so carry the context explicitly.
                import contextvars as _ctx
                ctx = _ctx.copy_context()
                output = await asyncio.wait_for(
                    loop.run_in_executor(
                        self._thread_pool,
                        lambda: ctx.run(lambda: tool.fn(**arguments)),
                    ),
                    timeout=tool.timeout_sec,
                )

            # ── Serialize output ────────────────────────────
            output = self._serialize_output(output)

            # ── Memory cap (best-effort via tracemalloc) ────
            if watch_memory:
                peak_mb = self._memory_peak_mb()
                if peak_mb > self._max_memory_mb:
                    result.error = (
                        f"Tool '{tool.spec.name}' exceeded memory cap: "
                        f"peak {peak_mb:.1f}MB > "
                        f"{self._max_memory_mb}MB (best-effort measure)"
                    )
                    logger.warning(
                        "Tool '%s' exceeded memory cap: peak %.1fMB > %dMB",
                        tool.spec.name, peak_mb, self._max_memory_mb,
                    )
                else:
                    result.success = True
                    result.output = output
            else:
                result.success = True
                result.output = output

        except asyncio.TimeoutError:
            result.error = (
                f"Tool execution timed out after {tool.timeout_sec}s"
            )
            logger.warning(
                "Tool '%s' timed out after %ss", tool.spec.name, tool.timeout_sec
            )
        except PathTraversalError:
            # Security errors must propagate — never swallow
            raise
        except ToolValidationError as e:
            result.error = str(e)
            logger.warning(
                "Validation failed for tool '%s': %s",
                tool.spec.name, e,
            )
        except Exception as e:
            result.error = f"{type(e).__name__}: {e}"
            logger.debug(
                "Tool '%s' raised exception:\n%s",
                tool.spec.name,
                traceback.format_exc(),
            )

        finally:
            if watch_memory:
                self._end_memory_watch()
            elapsed = time.monotonic() - start
            result.duration_ms = int(elapsed * 1000)

        # Log at DEBUG level with truncated output (AC-2.8)
        out_log = repr(result.output)[:1000] if result.output else "(none)"
        logger.debug(
            "Tool '%s' executed in %dms — success=%s output=%s",
            tool.spec.name, result.duration_ms, result.success, out_log,
        )

        return result

    def shutdown(self) -> None:
        """Release thread-pool resources."""
        self._thread_pool.shutdown(wait=False)
        logger.info("ToolExecutor thread pool shut down.")

    # ───────────────────────────────────────────────────────────
    # Memory cap (best-effort, tracemalloc-based)
    # ───────────────────────────────────────────────────────────

    def _begin_memory_watch(self) -> None:
        """Start watching Python allocations for one tool execution.

        Uses :mod:`tracemalloc`, which is process-wide: measurements
        include allocations from concurrent threads, so the cap is a
        documented best-effort guard, not a hard OS-level limit. Native
        (non-Python) allocations are not tracked.
        """
        self._tracemalloc_owned = not tracemalloc.is_tracing()
        if self._tracemalloc_owned:
            tracemalloc.start()
        tracemalloc.reset_peak()

    def _memory_peak_mb(self) -> float:
        """Peak traced Python memory since the watch began, in MB."""
        _, peak = tracemalloc.get_traced_memory()
        return peak / (1024 * 1024)

    def _end_memory_watch(self) -> None:
        """Stop the watch; leave tracemalloc running if we didn't start it."""
        if self._tracemalloc_owned and tracemalloc.is_tracing():
            tracemalloc.stop()
        self._tracemalloc_owned = False

    # ───────────────────────────────────────────────────────────
    # Internal helpers
    # ───────────────────────────────────────────────────────────

    def _check_rate_limit(self, tool: Tool) -> tuple[bool, float]:
        """Check rate limit; returns (allowed, retry_after_sec)."""
        name = tool.spec.name
        if name not in self._rate_limits:
            self._rate_limits[name] = RateLimitState(
                limit_rpm=tool.rate_limit_rpm
            )
        return self._rate_limits[name].check()

    # ───────────────────────────────────────────────────────────
    # Mode gate (read-only modes with optional scoped writes)
    # ───────────────────────────────────────────────────────────

    def _minimal_escalation(
        self,
        tool: Tool,
        arguments: dict,
        mode: AgentMode,
    ) -> Optional[str]:
        """The minimal mode that would allow this mode-blocked call.

        Ladder (plan: docs/plan/ux-mode-model-injection-plan-2026-09-03.md,
        Phase 2):

        - EXPLORE + a write that fits in PLAN's scoped dir (docs/plan)
          → "plan" (the agent is drafting a plan document).
        - EXPLORE + a blocked MARKDOWN write outside docs/plan → "plan"
          too: the intent is a plan document; PLAN's prompt addendum
          declares the docs/plan confinement, so the retry (and its
          confinement error, if the path is still wrong) steers the file
          into place.
        - EXPLORE + anything else blocked → "write_test".
        - PLAN + anything blocked → "write_test" (plan approved, implement).
        - WRITE_NO_TEST / WRITE_TEST never reach the mode gate (their
          policies enforce nothing here) → None.

        The decision uses the same scoped-write check as the gate itself, so
        the suggestion is always mechanically accurate.
        """
        plan_policy = POLICIES.get(AgentMode.PLAN)
        if mode == AgentMode.EXPLORE and plan_policy is not None:
            if tool.spec.name in _SCOPED_WRITE_TOOLS and plan_policy.scoped_write_dirs:
                violation = self._scoped_write_violation(
                    tool.spec.name, arguments,
                    plan_policy.scoped_write_dirs, AgentMode.PLAN,
                )
                if violation is None:
                    return "plan"
                if self._looks_like_plan_document(arguments):
                    return "plan"
            return "write_test"
        if mode == AgentMode.PLAN:
            return "write_test"
        return None

    @staticmethod
    def _looks_like_plan_document(arguments: dict) -> bool:
        """True when a write's path argument names a markdown document."""
        for key, value in arguments.items():
            if key not in _PATH_ARG_NAMES or not isinstance(value, str):
                continue
            if value.lower().endswith((".md", ".markdown")):
                return True
        return False

    def _readonly_mode_blocker(
        self,
        tool: Tool,
        arguments: dict,
        mode: AgentMode,
        policy: Optional[Any],
    ) -> Optional[str]:
        """Return a veto reason if ``tool`` may not run in ``mode``.

        Returns ``None`` when the call is allowed (read-only tools always;
        non-read-only tools only when the policy carves out a scoped write
        directory AND the call writes solely inside it). Always fails
        closed: any ambiguity (unknown tool, missing path arg, path that
        can't be resolved) rejects the call.
        """
        if policy is None or not policy.allowed_read_only_only:
            return None  # write modes (or unknown mode) enforce nothing here

        if tool.spec.read_only:
            return None  # read-only tools always pass the mode gate

        # A non-read-only tool in a read-only mode: allowed only under the
        # scoped-write exception. The mode must declare a scope AND the
        # tool must be one we know how to confine to the supplied path.
        if not policy.scoped_write_dirs or tool.spec.name not in _SCOPED_WRITE_TOOLS:
            return (
                f"Tool '{tool.spec.name}' is not available in "
                f"{mode.value} mode (read-only)"
            )

        violation = self._scoped_write_violation(
            tool.spec.name, arguments, policy.scoped_write_dirs, mode
        )
        return violation  # None = allowed, else the error message

    def _scoped_write_violation(
        self,
        tool_name: str,
        arguments: dict,
        scoped_dirs: tuple[str, ...],
        mode: AgentMode,
    ) -> Optional[str]:
        """Check a scoped-write tool call against the allowed directories.

        Collects every argument named in :data:`_PATH_ARG_NAMES` from the
        call and confirms each one resolves inside one of ``scoped_dirs``.
        A tool with NO recognized path argument is rejected (write scope
        unknown). Fail closed on any path that can't be resolved.
        """
        path_args = {
            k: arguments[k]
            for k in _PATH_ARG_NAMES
            if k in arguments and isinstance(arguments[k], str)
        }
        if not path_args:
            return (
                f"Tool '{tool_name}' is not available in {mode.value} mode "
                f"(read-only): it does not expose a writable path"
            )

        try:
            workspace = _ported_common.get_workspace_root()
        except Exception:
            # No workspace boundary available → cannot confine → block.
            return (
                f"Tool '{tool_name}' is not available in {mode.value} mode "
                f"(read-only): workspace scope unavailable"
            )

        allowed_roots = [
            (workspace / sub).resolve() for sub in scoped_dirs
        ]

        for arg_name, raw_path in path_args.items():
            try:
                p = Path(raw_path)
                resolved = (
                    p.resolve()
                    if p.is_absolute()
                    else (workspace / raw_path).resolve()
                )
            except (ValueError, OSError):
                # Unresolvable path → treat as a definite violation.
                return (
                    f"In {mode.value} mode, writes are confined to "
                    f"{', '.join(scoped_dirs)}; '{tool_name}' argument "
                    f"'{arg_name}' could not be resolved"
                )

            if not any(
                resolved == root or root in resolved.parents
                for root in allowed_roots
            ):
                return (
                    f"In {mode.value} mode, writes are confined to "
                    f"{', '.join(scoped_dirs)}; '{tool_name}' argument "
                    f"'{arg_name}' ('{raw_path}') is outside those directories"
                )

        return None

    def _validate_arguments(
        self, spec: Any, args: dict
    ) -> None:
        """Validate arguments against the tool's JSON Schema.

        Args:
            spec: ToolSpec with ``required`` and ``parameters``.
            args: The arguments dict to validate.

        Raises:
            ToolValidationError: On missing required args or type mismatch.
        """
        # Check required args
        for req in spec.required:
            if req not in args:
                raise ToolValidationError(
                    spec.name,
                    f"Missing required argument: '{req}'",
                )

        # Type checking
        for key, value in args.items():
            if key not in spec.parameters:
                continue
            prop_schema = spec.parameters.get(key, {})
            expected_type = prop_schema.get("type", "string")
            if not self._type_check(value, expected_type):
                raise ToolValidationError(
                    spec.name,
                    f"Argument '{key}' expected type '{expected_type}', "
                    f"got '{type(value).__name__}'",
                )

    def _type_check(self, value: Any, expected_type: str) -> bool:
        """Check if value matches expected JSON Schema type."""
        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": (list, tuple),
            "object": dict,
            "null": type(None),
        }
        py_type = type_map.get(expected_type)
        if py_type is None:
            return True  # Unknown type, skip
        # Note: bool is subclass of int in Python — handle carefully
        if expected_type == "integer" and isinstance(value, bool):
            return False
        if expected_type == "number" and isinstance(value, bool):
            return False
        return isinstance(value, py_type)

    def _serialize_output(self, output: Any) -> Any:
        """Convert output to JSON-serializable format.

        Handles:
          - Primitives (str, int, float, bool, None)
          - Lists/tuples
          - Dicts
          - Objects with to_dict() method
          - Fallback to str()
        """
        if output is None:
            return None
        if isinstance(output, (str, int, float, bool)):
            return output
        if isinstance(output, (list, tuple)):
            return [self._serialize_output(item) for item in output]
        if isinstance(output, dict):
            return {
                str(k): self._serialize_output(v) for k, v in output.items()
            }
        if hasattr(output, "to_dict") and callable(output.to_dict):
            return self._serialize_output(output.to_dict())
        return str(output)
