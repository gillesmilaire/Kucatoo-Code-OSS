"""
Prompt-section pipeline — composable system-prompt context blocks.

Replaces the inline context assembly that used to live in
``BaseAgent._think()`` (project rules, mission contract, dead-end recall,
episodic memory recall, SkillDAG enrichment) with registered
``PromptSectionProvider`` objects assembled by ``PromptSectionAssembler``.

Design (docs/plan/harness-architecture-opportunities-2026-08-15.md §2.1,
pattern: deepseek-harness ``core/system-prompt``):

  - Each context source is one small provider with a stable ``name``,
    an ``order`` (assembly sequence), and a per-section ``token_budget``
    enforced centrally by the assembler.
  - The base prompt (agent prompt + mode policy + model-profile addenda +
    environment context) stays in ``BaseAgent._system_prompt_with_mode()``
    — identity of the model/mode, not per-run context. Providers append
    after it, in ``order``.
  - Every provider is fail-open: an exception is logged and the section
    is skipped — it can never break the query path (project convention).
  - Once-per-run gates (dead-end recall, memory recall) keep using
    ``state.context`` exactly as the inline code did, so run audits
    (``state.context["memory_recall"]``, ``"dead_ends_cited"``) are
    unchanged.

Adding a new context source = one provider class + ``assembler.add()``;
no edits to ``BaseAgent``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from model_harness.memory.dtos import estimate_tokens

logger = logging.getLogger(__name__)

# Default per-section build timeout (seconds). Sections are fail-open by
# contract; a section that exceeds this is skipped with a "timeout"
# outcome instead of stalling the system-prompt build — the incident
# class this guards against is a cold embedding engine (torch import +
# model load, up to ~90s) being triggered inside a section's recall/RAG
# path on the first query after a restart (2026-08-15). Providers doing
# legitimately slow work may override via a ``section_timeout`` attribute.
DEFAULT_SECTION_TIMEOUT_SEC = 10.0


# ---------------------------------------------------------------------------
# Run context — the inputs every provider may draw on
# ---------------------------------------------------------------------------

@dataclass
class RunContext:
    """Per-run inputs for prompt-section providers.

    ``state``/``harness`` are deliberately untyped (Any): providers run
    inside the agent loop where the concrete ``AgentState`` and
    ``ModelHarness`` are guaranteed, but this module must not import them
    (circular-import avoidance — the agents package imports this module).
    """

    goal: str = ""
    model_id: str = ""
    mode: Any = None
    state: Any = None
    harness: Any = None
    # Episodic-memory knobs mirrored from BaseAgent (memory provider).
    memory_recall_enabled: bool = True
    memory_recall_top_k: int = 5
    memory_recall_max_tokens: int = 600
    # Optional user identity for the personalization provider (set by the
    # web layer when it knows the caller; empty → section omitted).
    user_id: str = ""
    # Per-run section overrides (None = inherit HarnessConfig; False
    # forces the section off — used for lean subagent children).
    skills_catalog_enabled: Optional[bool] = None
    domain_context_enabled: Optional[bool] = None
    # Side-channel: providers may stash a human-readable notice here
    # (e.g. "recalled N memories"); ``BaseAgent._think`` surfaces them on
    # the step result, exactly like the old inline ``memory_notice``.
    notices: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Provider protocol + assembler
# ---------------------------------------------------------------------------

@runtime_checkable
class PromptSectionProvider(Protocol):
    """One system-prompt context block.

    Attributes:
        name: Stable identifier (used in assembler outcomes/notices).
        order: Assembly position relative to other providers (ascending).
        token_budget: Max tokens for this section (0 = uncapped); the
            assembler truncates over-budget sections.
    """

    name: str
    order: int
    token_budget: int

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        """Return the section text, or None when there is nothing to add.

        Must never raise for expected unavailability (return None); the
        assembler additionally guards against unexpected exceptions
        (fail-open).
        """
        ...  # pragma: no cover


@dataclass
class SectionOutcome:
    """What the assembler did with one provider (for tests/audits)."""

    name: str
    status: str  # "built" | "empty" | "failed"
    tokens: int = 0
    error: Optional[str] = None


def truncate_to_tokens(text: str, budget: int) -> str:
    """Trim ``text`` to roughly ``budget`` tokens (estimate_tokens-based).

    Cuts on a character estimate and appends a truncation marker, mirroring
    the PROJECT_RULES truncation convention.
    """
    if budget <= 0 or estimate_tokens(text) <= budget:
        return text
    # estimate_tokens ≈ len/4 for ASCII; cut conservatively then re-check.
    cut = max(1, int(budget * 4))
    while cut > 0 and estimate_tokens(text[:cut]) > budget:
        cut = int(cut * 0.9)
    return text[:cut].rstrip() + "\n... (truncated)"


class PromptSectionAssembler:
    """Assemble the system prompt from a base string + ordered sections."""

    def __init__(
        self,
        providers: Optional[list[Any]] = None,
        *,
        section_timeout: float = DEFAULT_SECTION_TIMEOUT_SEC,
    ):
        self._providers: list[Any] = []
        self.section_timeout = section_timeout
        for p in providers or []:
            self.add(p)

    def add(self, provider: Any) -> None:
        """Register a provider (kept sorted by (order, name))."""
        self._providers.append(provider)
        self._providers.sort(key=lambda p: (p.order, p.name))

    def remove(self, name: str) -> bool:
        """Remove a provider by name. Returns True when one was removed."""
        before = len(self._providers)
        self._providers = [
            p for p in self._providers if getattr(p, "name", None) != name
        ]
        return len(self._providers) < before

    def names(self) -> list[str]:
        """Provider names in assembly order (introspection/tests)."""
        return [getattr(p, "name", type(p).__name__) for p in self._providers]

    async def assemble(
        self, base: str, ctx: RunContext
    ) -> tuple[str, dict[str, SectionOutcome]]:
        """Return ``(system_content, outcomes)``.

        ``base`` leads; each provider's non-empty section follows, joined
        by blank lines, in ``order``. Fail-open per provider — exceptions
        AND build timeouts (``section_timeout``, default 10s) skip the
        section; the outcome records which happened.
        """
        parts: list[str] = [base]
        outcomes: dict[str, SectionOutcome] = {}
        for provider in self._providers:
            name = getattr(provider, "name", type(provider).__name__)
            timeout = float(
                getattr(provider, "section_timeout", None)
                or self.section_timeout
            )
            try:
                text = await asyncio.wait_for(
                    provider.build_section(ctx), timeout=timeout
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Prompt section '%s' timed out after %.1fs (skipped)",
                    name, timeout,
                )
                outcomes[name] = SectionOutcome(
                    name, status="timeout",
                    error=f"timed out after {timeout:.1f}s",
                )
                continue
            except Exception as e:  # fail-open — never break the query path
                logger.warning(
                    "Prompt section '%s' failed (skipped): %s", name, e
                )
                outcomes[name] = SectionOutcome(
                    name, status="failed", error=f"{type(e).__name__}: {e}"
                )
                continue
            if not text or not text.strip():
                outcomes[name] = SectionOutcome(name, status="empty")
                continue
            budget = int(getattr(provider, "token_budget", 0) or 0)
            text = truncate_to_tokens(text, budget)
            parts.append(text)
            outcomes[name] = SectionOutcome(
                name, status="built", tokens=estimate_tokens(text)
            )
        return "\n\n".join(parts), outcomes


# ---------------------------------------------------------------------------
# Project rules (migrated verbatim from agents/base.py)
# ---------------------------------------------------------------------------

_PROJECT_RULES_MAX_CHARS = 3500

_project_rules_cache: Optional[str] = None
_project_rules_loaded: bool = False


def _load_project_rules() -> str:
    """Return the cached project-rules block, or ``""`` if unavailable."""
    global _project_rules_cache, _project_rules_loaded
    if _project_rules_loaded:
        return _project_rules_cache or ""
    _project_rules_loaded = True
    try:
        rules_path = os.environ.get("PROJECT_RULES_PATH", "")
        if not rules_path:
            root = Path(__file__).resolve().parents[2]
            rules_path = str(root / "PROJECT_RULES.md")
        p = Path(rules_path)
        if not p.is_file():
            return ""
        text = p.read_text(encoding="utf-8").strip()
        if not text:
            return ""
        if len(text) > _PROJECT_RULES_MAX_CHARS:
            text = text[:_PROJECT_RULES_MAX_CHARS] + "\n... (truncated)"
        _project_rules_cache = (
            f"=== Project Rules ===\n{text}\n=== End Project Rules ==="
        )
        return _project_rules_cache
    except Exception:
        return ""


def reset_project_rules_cache() -> None:
    """Reset the PROJECT_RULES.md cache (tests set PROJECT_RULES_PATH)."""
    global _project_rules_cache, _project_rules_loaded
    _project_rules_cache = None
    _project_rules_loaded = False


class ProjectRulesSection:
    """The operator cheat-sheet block (PROJECT_RULES.md, cached, fail-open)."""

    name = "project_rules"
    order = 30
    token_budget = 1000

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        return _load_project_rules() or None


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Workspace census (fix 6, 2026-09-04 — false-premise grounding)
# ---------------------------------------------------------------------------

class WorkspaceCensusSection:
    """Deterministic workspace census (top level only, fail-open): root,
    entries, package manifests, and web-framework markers in root-level
    .py files — grounded facts so the agent cannot invent an app the
    workspace does not contain. The 2026-09-04 Test 3 runs each fabricated
    a write to docs/plan/ because the query ("add a health check
    endpoint") presupposed an app that does not exist; the census makes the
    absence visible in the system prompt itself."""

    name = "census"
    order = 35
    token_budget = 300

    _MANIFEST_NAMES = (
        "requirements.txt", "pyproject.toml", "setup.py", "package.json",
    )
    _FRAMEWORK_MARKERS = (
        "flask", "fastapi", "django", "uvicorn", "http.server", "aiohttp",
    )

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        from model_harness.tools.ported import common as ported_common

        try:
            root = Path(ported_common.get_workspace_root())
            entries = sorted(
                e.name for e in root.iterdir() if not e.name.startswith(".")
            )
            if not entries:
                entries = ["(workspace is empty)"]
            top = ", ".join(entries[:20])
            if len(entries) > 20:
                top += f", ... (+{len(entries) - 20} more)"
            manifests = [
                m for m in self._MANIFEST_NAMES if (root / m).exists()
            ]
            py_files = sorted(root.glob("*.py"))
            markers: list[str] = []
            for e in py_files[:60]:
                try:
                    if e.stat().st_size > 200_000:
                        continue
                    text = e.read_text(
                        encoding="utf-8", errors="ignore"
                    ).lower()
                except OSError:
                    continue
                for m in self._FRAMEWORK_MARKERS:
                    if m in text and m not in markers:
                        markers.append(m)
        except OSError:
            return None
        return "\n".join([
            "=== Workspace census (verified by the harness, not the model) ===",
            f"Root: {root}",
            f"Top-level entries: {top}",
            f"Package manifests: {', '.join(manifests) or 'none'}",
            f"Python files at root: {len(py_files)}",
            "Web-framework markers in root .py files: "
            + (", ".join(sorted(markers)) or "none"),
        ])


# ---------------------------------------------------------------------------
# Mission contract (migrated from BaseAgent._mission_contract_block; the
# Open-questions line was reworded 2026-09-04 after a run misread
# "Open questions: none" as a ban on asking the user — see
# docs/plan/ux-mode-model-injection-plan-2026-09-03.md, fix 6)
# ---------------------------------------------------------------------------

class MissionContractSection:
    """Deterministic per-run contract: objective/constraints/verification."""

    name = "mission"
    order = 40
    token_budget = 400

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        mission = getattr(ctx.state, "mission", None) if ctx.state else None
        if mission is None:
            return None
        open_q = "; ".join(mission.open_questions) or "none"
        return "\n".join([
            "=== Mission contract ===",
            f"Objective: {mission.objective}",
            "Constraints: " + ("; ".join(mission.constraints) or "none"),
            "Verification: "
            + ("; ".join(mission.verification_criteria) or "none"),
            f"Open questions (pre-registered): {open_q}",
            "Clarification policy: asking the user via the ask_user tool is "
            "always permitted and preferred over guessing when scope, "
            "target files, or requirements are ambiguous.",
        ])


# ---------------------------------------------------------------------------
# Dead-end recall (migrated verbatim from BaseAgent._think)
# ---------------------------------------------------------------------------

class DeadEndRecallSection:
    """Per-workspace log of past failed/blocked runs; once per run."""

    name = "deadends"
    order = 50
    token_budget = 300

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        state = ctx.state
        if state is None or state.context.get("dead_end_recall"):
            return None
        state.context["dead_end_recall"] = True
        from model_harness.agents.deadends import (
            find_relevant_deadends,
            format_deadend_block,
        )

        entries = find_relevant_deadends(state.goal)
        if not entries:
            return None
        state.context["dead_ends_cited"] = len(entries)
        return format_deadend_block(entries)


# ---------------------------------------------------------------------------
# Episodic memory recall (migrated verbatim from BaseAgent._think +
# _recall_relevant_memories — same state records, same token cap)
# ---------------------------------------------------------------------------

class MemoryRecallSection:
    """Relevant memories injected once per run; bounded by token cap."""

    name = "memory"
    order = 60
    token_budget = 600

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        state = ctx.state
        if not ctx.memory_recall_enabled or state is None:
            return None
        if state.context.get("memory_recall"):
            return None
        record: dict = {"count": 0, "query": state.goal}
        state.context["memory_recall"] = record

        memory = getattr(ctx.harness, "memory_systems", None)
        if memory is None:
            record["available"] = False
            return None
        record["available"] = True
        try:
            # Prefer the MemorySystems facade API (retrieve); fall back to
            # the bare MemoryManager API (recall).
            if hasattr(memory, "retrieve"):
                items = await memory.retrieve(
                    query=state.goal, top_k=ctx.memory_recall_top_k
                )
            else:
                items = await memory.recall(
                    state.goal, top_k=ctx.memory_recall_top_k
                )
        except Exception as e:
            logger.warning("Memory recall failed (non-fatal): %s", e)
            record["error"] = f"{type(e).__name__}: {e}"
            return None

        # Bound the block: top-k items (already applied by the store) and a
        # token cap so long memories can't flood the system prompt.
        lines: list[str] = []
        tokens = 0
        for item in items or []:
            text = str(getattr(item, "content", item) or "").strip()
            if not text:
                continue
            line = f"- {text[:300]}"
            line_tokens = estimate_tokens(line)
            if lines and tokens + line_tokens > ctx.memory_recall_max_tokens:
                break
            lines.append(line)
            tokens += line_tokens
        if not lines:
            return None

        record["count"] = len(lines)
        record["notice"] = f"recalled {len(lines)} memories"
        ctx.notices["memory"] = record["notice"]
        return (
            "=== Relevant memory (from previous runs) ===\n"
            + "\n".join(lines)
        )


# ---------------------------------------------------------------------------
# SkillDAG enrichment (migrated verbatim from BaseAgent._think)
# ---------------------------------------------------------------------------

class SkillDagSection:
    """Optional SkillDAG sidecar context block (fail-open, self-gating).

    ``enrich_with_skilldag`` returns "" when the integration is disabled
    (SKILLDAG_ENABLED=false), the sidecar is down, or nothing matches —
    callers append the result unconditionally.
    """

    name = "skilldag"
    order = 70
    token_budget = 400

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        import asyncio

        from model_harness.skilldag import enrich_with_skilldag

        block = await asyncio.to_thread(
            enrich_with_skilldag,
            ctx.state.goal if ctx.state else ctx.goal,
        )
        return block or None


# ---------------------------------------------------------------------------
# Skills catalog (NEW — §2.3: skills become model-visible)
# ---------------------------------------------------------------------------

# Compact cap for the catalog block: header + one line per skill.
SKILL_CATALOG_MAX_TOKENS = 300
# How many committed skills to list before the token cap cuts in.
SKILL_CATALOG_MAX_SKILLS = 12


def format_skill_catalog(
    skill_library: Any, goal: str = "", caller: Any = None
) -> str:
    """Render only skills visible to this caller.

    Ordinary callers see committed, non-deprecated registry content. The
    production_ops profile sees only explicitly promoted production skills
    injected by its parent/server; its generic catalog is empty by default.
    """
    caller_type = (
        caller if isinstance(caller, str)
        else getattr(caller, "agent_type", "") or getattr(
            getattr(caller, "state", None), "agent_type", ""
        )
    )
    if caller_type == "production_ops":
        skills = [
            skill for skill in (
                getattr(skill_library, "production_skills", None) or []
            )
            if getattr(skill, "admission", None) == "production"
            and not getattr(skill, "deprecated", False)
        ]
    else:
        registry = getattr(skill_library, "registry", None)
        if registry is None:
            return ""
        try:
            skills = registry.list_skills()  # committed, non-deprecated
        except Exception:
            return ""
    if not skills:
        return ""

    goal_l = (goal or "").lower()
    if goal_l:
        def relevance(s: Any) -> int:
            score = 0
            if s.name and s.name.lower() in goal_l:
                score += 2
            if s.description and s.description.lower() in goal_l:
                score += 1
            for tag in s.tags or []:
                if tag and tag.lower() in goal_l:
                    score += 1
            return score

        skills = sorted(skills, key=relevance, reverse=True)

    lines = [
        "=== Available skills ===",
        "Invoke a skill with the use_skill tool "
        "(skill_id + params as a JSON object).",
    ]
    count = 0
    for skill in skills:
        if count >= SKILL_CATALOG_MAX_SKILLS:
            break
        params = ", ".join(
            (p.name + ("*" if p.required else ""))
            + (f" ({p.description[:40]})" if p.description else "")
            for p in (skill.parameters or [])[:4]
        )
        line = f"- {skill.id}: {skill.description or skill.name}"
        if params:
            line += f" | params: {params}"
        lines.append(line)
        count += 1
    text = "\n".join(lines)
    if truncate_to_tokens(text, SKILL_CATALOG_MAX_TOKENS) != text:
        # Budget hit: drop trailing skill lines until it fits.
        while (
            len(lines) > 2
            and estimate_tokens("\n".join(lines)) > SKILL_CATALOG_MAX_TOKENS
        ):
            lines.pop()
        text = "\n".join(lines)
    return text


class ReferencesSection:
    """List available read-only grants without inlining their contents."""

    name = "references"
    order = 75
    token_budget = 500

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        from model_harness import references
        from model_harness.tools.ported.common import get_workspace_root

        try:
            records = references.list_records(
                active_workspace=get_workspace_root())
        except references.ReferenceError:
            return None
        lines = [
            "=== Read-only references ===",
            "Use reference_list, reference_read, and reference_search with "
            "the reference_id. For a multi-page website crawl, use "
            "reference_crawl: it checks robots.txt and asks the user before "
            "fetching pages. These grants never permit writes.",
        ]
        for record in records:
            if not record.get("available"):
                continue
            source = record.get("source") or {}
            location = (source.get("path") or source.get("url")
                        or source.get("catalog_id") or "")
            if record.get("type") == "github":
                location = f"{source.get('owner', '')}/{source.get('repo', '')}"
            lines.append(
                f"- {record.get('name', 'reference')} "
                f"({record.get('type', 'unknown')}; "
                f"reference_id={record.get('id', '')}): {location}")
        return "\n".join(lines) if len(lines) > 2 else None


class SkillsCatalogSection:
    """List committed skills + how to invoke them (§2.3 skill visibility)."""

    name = "skills_catalog"
    order = 80
    token_budget = SKILL_CATALOG_MAX_TOKENS

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        harness = ctx.harness
        if harness is None:
            return None
        if ctx.skills_catalog_enabled is False:
            return None  # per-run override (lean subagent children)
        config = getattr(harness, "config", None)
        if not getattr(config, "skills_agent_enabled", True):
            return None
        caller = getattr(ctx.state, "agent_type", "") if ctx.state else ""
        dedicated = getattr(ctx.state, "skill_library", None) if ctx.state else None
        skill_library = (dedicated if caller == "production_ops" and dedicated is not None
                         else getattr(harness, "skill_library", None))
        if skill_library is None:
            return None
        return format_skill_catalog(
            skill_library,
            ctx.state.goal if ctx.state else ctx.goal,
            caller=caller,
        ) or None


# ---------------------------------------------------------------------------
# Domain context (NEW — wires the H7 DomainKit into agent prompts)
# ---------------------------------------------------------------------------

class DomainContextSection:
    """RAG context for the detected domain (H7, previously unwired).

    Detects the domain from the run goal; above the confidence threshold
    a non-``general`` detection injects the domain's knowledge-base
    context. Fail-open; omitted when detection is low-confidence.
    """

    name = "domain_context"
    order = 90
    token_budget = 400

    min_confidence: float = 0.4

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        harness = ctx.harness
        if harness is None:
            return None
        if ctx.domain_context_enabled is False:
            return None  # per-run override (lean subagent children)
        config = getattr(harness, "config", None)
        if not getattr(config, "domain_context_enabled", True):
            return None
        domain_kit = getattr(harness, "domain_kit", None)
        if domain_kit is None:
            return None
        goal = ctx.state.goal if ctx.state else ctx.goal
        if not goal:
            return None
        detection = await domain_kit.detect_domain(goal)
        domain_id = getattr(detection, "domain_id", None)
        confidence = float(getattr(detection, "confidence", 0.0) or 0.0)
        if ctx.state is not None:
            ctx.state.context["domain_detection"] = {
                "domain": domain_id,
                "confidence": confidence,
            }
        if not domain_id or confidence < self.min_confidence:
            return None
        context = await domain_kit.get_prompt_context(domain_id, goal)
        if not context or not context.strip():
            return None
        return f"=== Domain context ({domain_id}) ===\n{context}"


# ---------------------------------------------------------------------------
# User profile (NEW — wires the H8 UserProfiles into agent prompts)
# ---------------------------------------------------------------------------

class UserProfileSection:
    """Personalization context for the known user (H8, previously unwired).

    Requires an explicit ``ctx.user_id`` (set by the web layer when the
    caller is identified); omitted otherwise. Fail-open; empty profiles
    produce no section.
    """

    name = "user_profile"
    order = 100
    token_budget = 200

    async def build_section(self, ctx: RunContext) -> Optional[str]:
        harness = ctx.harness
        if harness is None or not ctx.user_id:
            return None
        config = getattr(harness, "config", None)
        if not getattr(config, "user_profile_context_enabled", True):
            return None
        profiles = getattr(harness, "user_profiles", None)
        if profiles is None:
            return None
        text = await profiles.get_system_prompt_context(ctx.user_id)
        if not text or not text.strip():
            return None
        return f"=== User preferences ===\n{text}"


# ---------------------------------------------------------------------------
# Default assembler
# ---------------------------------------------------------------------------

def build_default_assembler() -> PromptSectionAssembler:
    """The stock section set, in the pre-pipeline assembly order
    (project rules → mission → dead-ends → memory → SkillDAG) followed by
    the model-visible sections (references → skills → domain → user prefs).
    """
    return PromptSectionAssembler([
        ProjectRulesSection(),
        WorkspaceCensusSection(),
        MissionContractSection(),
        DeadEndRecallSection(),
        MemoryRecallSection(),
        SkillDagSection(),
        ReferencesSection(),
        SkillsCatalogSection(),
        DomainContextSection(),
        UserProfileSection(),
    ])
