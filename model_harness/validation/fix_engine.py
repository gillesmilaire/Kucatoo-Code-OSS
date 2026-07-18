"""Fix engine: hand the captured failure to an LLM agent and let it patch
workspace files.

The escalation chain is a list of ``model_id`` strings. After
``tries_per_model`` failed attempts on the SAME error signature, the chain
advances to the next model. A model that returns an unrecoverable provider
error (quota/balance/auth) is marked dead for the rest of the run.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re

from model_harness.validation.dtos import FailureBundle, ValidationConfig

logger = logging.getLogger(__name__)


# Substrings that mark an LLM error as UNRECOVERABLE for this run — the
# provider is out of quota/balance, has bad auth, or is hard-blocked.
# Retrying is pure waste; the chain disables the model and escalates.
# Match is a case-insensitive substring on the raw exception text.
UNRECOVERABLE_ERROR_MARKERS = (
    "insufficient balance",
    "quota",
    "billing",
    "error code: 401",
    "error code: 403",
    "invalid_api_key",
    "unauthorized",
    "authentication",
    "permission denied",
)


def is_unrecoverable_provider_error(msg: str) -> bool:
    """True if ``msg`` indicates the provider is dead for this run."""
    if not msg:
        return False
    low = msg.lower()
    return any(marker in low for marker in UNRECOVERABLE_ERROR_MARKERS)


# ---------------------------------------------------------------------------
# Provider chain
# ---------------------------------------------------------------------------

class ProviderChain:
    """Per-signature attempt budgets + model escalation."""

    def __init__(self, chain: list[str], tries_per_model: int = 3):
        if not chain:
            raise ValueError("ProviderChain requires a non-empty model chain")
        self.chain = list(chain)
        self.tries_per_model = tries_per_model
        self._index = 0
        # error_signature -> { model_id -> attempt_count }
        self._counts: dict[str, dict[str, int]] = {}
        # model_id -> reason; disabled for the rest of the run
        self._dead: dict[str, str] = {}

    @property
    def current(self) -> str:
        # Skip past any model that's been marked dead this run.
        while (
            self._index < len(self.chain) - 1
            and self.chain[self._index] in self._dead
        ):
            self._index += 1
        return self.chain[min(self._index, len(self.chain) - 1)]

    def record_attempt(self, signature: str) -> tuple[str, bool]:
        """Record an attempt; return ``(model_id, escalated)``.

        After ``tries_per_model`` attempts on the SAME signature, advance
        to the next model (escalated=True). A NEW signature gets a fresh
        budget on the current model.
        """
        model = self.current
        bucket = self._counts.setdefault(signature, {})
        bucket[model] = bucket.get(model, 0) + 1
        escalated = False
        if (
            bucket[model] >= self.tries_per_model
            and self._index < len(self.chain) - 1
        ):
            self._index += 1
            escalated = True
            logger.info(
                "ProviderChain: escalating past %s on signature %r -> %s",
                model, signature, self.current,
            )
        return model, escalated

    def mark_dead(self, model_id: str, reason: str) -> None:
        """Disable ``model_id`` for the rest of this run and advance."""
        if model_id not in self._dead:
            self._dead[model_id] = reason
            logger.info(
                "ProviderChain: disabling %r for this run — %s",
                model_id, reason,
            )
        if (
            self._index < len(self.chain)
            and self.chain[self._index] == model_id
            and self._index < len(self.chain) - 1
        ):
            self._index += 1

    def exhausted(self) -> bool:
        """True when every model is dead or the index ran off the end."""
        if self._index >= len(self.chain):
            return True
        return all(m in self._dead for m in self.chain)


# ---------------------------------------------------------------------------
# Prompt building
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are an expert Python web-app debugger inside an automated "
    "validation harness. Your sole job is to read the failure evidence and "
    "apply a MINIMAL code patch to the workspace files using the available "
    "file-editing tools: write_file, apply_diff, replace_in_file, "
    "edit_file_line, read_file_lines.\n\n"
    "Rules:\n"
    "1. Use write_file / apply_diff / replace_in_file / edit_file_line to "
    "make changes; use read_file_lines to inspect files first.\n"
    "2. If the failure is `ModuleNotFoundError` for a package not in "
    "requirements.txt, add the EXACT imported package name (e.g. add "
    "`fastapi` for `from fastapi import FastAPI`, NOT `flask`). Do not "
    "add framework dependencies you assume are needed — match the import.\n"
    "3. Do not refactor unrelated code.\n"
    "4. Do not write tests.\n"
    "5. Fix the ROOT CAUSE. The traceback shows where the error surfaced, "
    "but the fix often belongs in the file that DEFINES the symbol.\n"
    "6. The app must bind the port from the PORT environment variable "
    "(`int(os.environ.get('PORT', 8080))`) and must NOT run in debug mode.\n"
    "7. After applying the fix, stop — the harness will re-test the app.\n"
)


def build_fix_prompt(
    bundle: FailureBundle,
    config: ValidationConfig,
    relevant_file_contents: dict,
) -> str:
    """Compose the user prompt describing one failure for the fix agent."""
    parts: list[str] = []
    parts.append(f"## Validation failure")
    parts.append(f"Phase: **{bundle.phase}**")
    parts.append(f"Error type: `{bundle.error_type}`")
    parts.append(f"Error message: {bundle.message}")

    hint_text = (config.validation_hints or "").strip()
    if hint_text:
        parts.append("\n### User validation notes\n" + hint_text[:2000])

    if bundle.traceback:
        parts.append(
            "\n### Python traceback\n```\n" + bundle.traceback[-1500:] + "\n```"
        )
    if bundle.stderr_tail:
        parts.append(
            "\n### App stderr (tail)\n```\n" + bundle.stderr_tail[-1200:] + "\n```"
        )
    if bundle.stdout_tail:
        parts.append(
            "\n### App stdout (tail)\n```\n" + bundle.stdout_tail[-800:] + "\n```"
        )

    if bundle.failed_probes:
        parts.append("\n### Failed HTTP probes")
        for fp in bundle.failed_probes[:5]:
            parts.append(
                f"- `{fp.get('method')} {fp.get('path')}` -> "
                f"status `{fp.get('status')}`"
            )
            snip = fp.get("error", "")
            if snip:
                parts.append("  ```\n  " + snip[:300].replace("\n", "\n  ") + "\n  ```")

    if relevant_file_contents:
        parts.append("\n### Relevant file contents")
        for rel, content in list(relevant_file_contents.items())[:4]:
            parts.append(f"\n#### {rel}\n```python\n{content}\n```")

    parts.append(
        "\n---\nApply the smallest possible fix using the file-editing "
        "tools. After your change, the harness will reboot the app and "
        "re-probe. Do NOT re-run the app yourself."
    )
    return "\n".join(parts)


_FILE_HINT_RE = re.compile(r'File "([^"]+)"')


def relevant_files_from_traceback(
    traceback: str, workspace_root: str
) -> list[str]:
    """Extract workspace-relative file paths from a Python traceback.

    Remaps ``/workspace/...`` container paths onto the host workspace,
    keeps only files that exist, dedupes, caps at 4.
    """
    if not traceback:
        return []
    found: list[str] = []
    ws_fwd = os.path.abspath(workspace_root).replace("\\", "/")
    for m in _FILE_HINT_RE.finditer(traceback):
        candidate = (m.group(1) or "").replace("\\", "/")
        if not candidate:
            continue
        rel = ""
        if candidate.startswith("/workspace/"):
            rel = candidate[len("/workspace/"):]
        elif candidate in ws_fwd or candidate.startswith(ws_fwd + "/"):
            rel = candidate[len(ws_fwd):].lstrip("/")
        else:
            # Bare relative path — keep if it exists in the workspace.
            rel = candidate
        full = os.path.join(workspace_root, rel.replace("/", os.sep))
        if rel and os.path.isfile(full):
            found.append(rel)

    seen: set[str] = set()
    out: list[str] = []
    for f in found:
        norm = f.replace("\\", "/")
        if norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
    return out[:4]


# ---------------------------------------------------------------------------
# Fix engine
# ---------------------------------------------------------------------------

_SNAPSHOT_EXTS = (".py", ".txt", ".html", ".css", ".js", ".json", ".yml",
                  ".toml", ".cfg")


def _snapshot_workspace(workspace_root: str) -> dict:
    """Map of relpath -> (mtime_ns, size) for source files."""
    snap: dict[str, tuple[int, int]] = {}
    for root, dirs, names in os.walk(workspace_root):
        dirs[:] = [
            d for d in dirs
            if d not in ("venv", ".venv", "__pycache__", "node_modules",
                         ".git", "logs")
        ]
        for name in names:
            if not name.endswith(_SNAPSHOT_EXTS):
                continue
            full = os.path.join(root, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = os.path.relpath(full, workspace_root)
            snap[rel] = (st.st_mtime_ns, st.st_size)
    return snap


def _read_file_safe(workspace_root: str, rel: str, max_chars: int = 8000) -> str:
    full = os.path.join(workspace_root, rel.replace("/", os.sep))
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            data = f.read(max_chars + 1)
        if len(data) > max_chars:
            return data[:max_chars] + "\n... [truncated]"
        return data
    except OSError as exc:
        return f"[could not read {rel}: {exc}]"


class FixEngine:
    """Drives one LLM fix attempt per failure bundle."""

    def __init__(self, config: ValidationConfig, chain: ProviderChain, fix_runner):
        self.config = config
        self.chain = chain
        self.fix_runner = fix_runner
        # Set by attempt_fix so callers can log which model acted.
        self.last_model_id: str = ""
        self.last_escalated: bool = False

    async def attempt_fix(self, bundle: FailureBundle) -> str:
        """Returns 'fix_applied' | 'unchanged' | 'llm_error'."""
        model_id, escalated = self.chain.record_attempt(bundle.signature())
        self.last_model_id = model_id
        self.last_escalated = escalated

        before = await asyncio.to_thread(
            _snapshot_workspace, self.config.workspace_root
        )

        relevant = relevant_files_from_traceback(
            bundle.traceback, self.config.workspace_root
        )
        contents = {
            rel: _read_file_safe(self.config.workspace_root, rel)
            for rel in relevant[:4]
        }
        prompt = build_fix_prompt(bundle, self.config, contents)

        try:
            await self.fix_runner(
                model_id,
                SYSTEM_PROMPT,
                prompt,
                self.config.llm_call_timeout_seconds,
            )
        except Exception as exc:
            msg = str(exc)
            logger.warning("FixEngine: LLM fix attempt failed: %s", msg)
            if is_unrecoverable_provider_error(msg):
                self.chain.mark_dead(model_id, msg)
            return "llm_error"

        after = await asyncio.to_thread(
            _snapshot_workspace, self.config.workspace_root
        )
        return "fix_applied" if after != before else "unchanged"


class AgentFixRunner:
    """Default fix_runner: spin up a fresh react agent on the harness.

    CAVEAT — workspace roots are module-global: ``ToolSystem`` sets the
    builtin + ported-common module-global workspace roots, so the ad-hoc
    ToolSystem built here re-points the harness's file tools at the
    VALIDATED workspace for the duration of the fix. Concurrent
    validations are therefore NOT supported. No restore is needed in
    production (the next ToolSystem construction resets the roots to its
    own workspace), but TESTS must snapshot/restore both
    ``model_harness.tools.builtin.WORKSPACE_ROOT`` and
    ``model_harness.tools.ported.common.WORKSPACE_ROOT``.
    """

    def __init__(self, harness, config: ValidationConfig):
        self.harness = harness
        self.config = config

    async def __call__(
        self,
        model_id: str,
        system_prompt: str,
        prompt: str,
        budget_seconds: float,
    ) -> str:
        from pathlib import Path

        from model_harness.agents import AgentFramework
        from model_harness.tools import ToolSystem

        ts = ToolSystem(
            workspace_root=Path(self.config.workspace_root), max_workers=2
        )
        try:
            framework = AgentFramework(harness=self.harness, tool_system=ts)
            agent = framework.create_agent(
                agent_type="react",
                model_id=model_id,
                max_steps=8,
                auto_confirm_tools=True,
                mode="write_test",
                system_prompt=system_prompt,
            )

            async def _collect() -> str:
                parts: list[str] = []
                async for step in agent.run(prompt):
                    thought = getattr(step, "thought", "") or ""
                    if thought:
                        parts.append(thought)
                return "\n".join(parts)

            return await asyncio.wait_for(_collect(), timeout=budget_seconds)
        finally:
            ts.executor.shutdown()
