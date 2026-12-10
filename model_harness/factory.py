"""
Factory functions for quick-start harness creation.

These factories wrap common compositions of modules so users don't need
to manually wire every dependency.

Three presets:

- :func:`create_minimal_harness` — registry only (Phase 0). Synchronous.
- :func:`create_agent_harness` — registry + provider mesh + tools + agents.
  Async (must be awaited). Good for applications that need routing and
  multi-step reasoning but not the full feature set.
- :func:`create_full_harness` — *every* subsystem wired: provider mesh,
  tools, agents, tiered memory, workflows, skills, domains, user profiles.
  Async (must be awaited). This is what the web application uses.
- :func:`create_full_harness_sync` — a synchronous wrapper around
  :func:`create_full_harness` for callers that are not running inside an
  event loop (e.g. a one-off script).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from model_harness.core.config import (
    HarnessConfig,
    ProviderConfig,
    DEFAULT_PROVIDERS,
)
from model_harness.core.harness import ModelHarness


def _resolve_workspace_root(workspace_root: Optional[Path], base: str) -> Path:
    """Resolve the tool workspace root.

    Precedence: explicit ``workspace_root`` arg > the persisted active
    workspace (``<base>/active_workspace.json``, written by the web app's
    POST /api/workspaces/activate or /api/projects/activate — honored
    when the path still exists and either sits under the WORKSPACE_DIR
    root or is a registered Kucatoo-Sites project) > WORKSPACE_DIR env >
    <parent of base>/workspace.
    """
    if workspace_root is not None:
        return Path(workspace_root).expanduser()
    ws_root = (
        (os.environ.get("WORKSPACE_DIR") and Path(os.environ["WORKSPACE_DIR"]))
        or Path(base).resolve().parent / "workspace"
    )
    ws_root = ws_root.expanduser()
    try:
        import json
        active_file = Path(base) / "active_workspace.json"
        if active_file.is_file():
            raw = json.loads(active_file.read_text(encoding="utf-8")).get("path")
            if raw:
                active = Path(raw).expanduser().resolve()
                if active.is_dir():
                    try:
                        active.relative_to(ws_root.resolve())
                        return active
                    except ValueError:
                        pass
                    # Outside the workspaces root: only honor registered
                    # Kucatoo-Sites project roots or native projects under
                    # the PROJECTS_ROOT directory.
                    from model_harness.core.projects import (
                        is_project_path,
                        is_native_project_path,
                    )
                    if is_project_path(active) or is_native_project_path(active):
                        return active
    except Exception:
        pass  # a stale/corrupt active-workspace file just falls back
    return ws_root


def create_minimal_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
) -> ModelHarness:
    """Create a minimal harness with model registry only.

    No provider mesh, agent, or other modules are plugged in.
    The harness can still query models once a provider mesh is added.

    Args:
        config: Optional HarnessConfig. If None, a default is used.
        models: Optional list of provider configs. If None, uses DEFAULT_PROVIDERS.

    Returns:
        A ModelHarness instance ready for further configuration.
    """
    if config is None:
        providers = list(models) if models is not None else list(DEFAULT_PROVIDERS)
        if models is None:
            # OpenRouter BYOK models ride along with the default registry only.
            # A caller that passes explicit ``models`` or ``config`` gets exactly
            # what it asked for, which keeps every test hermetic. Fail-open: no
            # catalogue, no flag, or the kill switch → an empty list.
            from model_harness.openrouter import policy as openrouter_policy

            providers.extend(openrouter_policy.extra_providers())
        config = HarnessConfig(providers=providers)
    elif models is not None:
        config.providers = models

    harness = ModelHarness(config=config)
    return harness


async def create_agent_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
    use_memory: bool = False,
    *,
    workspace_root: Optional[Path] = None,
) -> ModelHarness:
    """Create a harness with provider mesh, tools, and agent capabilities.

    Wires:
        provider_mesh, tool_system, agent_framework  (and memory if requested).

    Args:
        config: Optional HarnessConfig.
        models: Optional list of provider configs.
        use_memory: If True, also wires the tiered memory subsystem.
        workspace_root: Root directory for file-based tools. Defaults to cwd.

    Returns:
        An initialized ModelHarness with the subsystems plugged in.
    """
    harness = create_minimal_harness(config=config, models=models)

    # Lazy imports keep ``import model_harness`` cheap for minimal users and
    # avoid importing heavy optional deps (chromadb, sentence-transformers)
    # unless the full/agent factory is actually called.
    from model_harness.mesh import ProviderMesh
    from model_harness.tools import ToolSystem
    from model_harness.agents import AgentFramework

    mesh = ProviderMesh(harness=harness)
    harness.use(mesh)
    await mesh.start_health_checks()

    # Resolve the tool workspace (see create_full_harness for full precedence).
    import os as _os_a
    # Resolve the tool workspace (see create_full_harness for full rationale:
    # workspace holds user-generated files, placed as a sibling of DATA_DIR).
    _agent_base = (
        _os_a.environ.get("DATA_DIR")
        or _os_a.environ.get("HARNESS_DATA_DIR")
        or "data"
    )
    ws = _resolve_workspace_root(workspace_root, _agent_base)
    ws.mkdir(parents=True, exist_ok=True)
    ts = ToolSystem(workspace_root=ws)
    harness.use(ts)

    from model_harness.validation import register_validation_tools
    register_validation_tools(ts.registry, harness)
    await ts.connect_mcp_servers(harness.config)

    af = AgentFramework(harness=harness, tool_system=ts)
    harness.use(af)

    if use_memory:
        await _wire_memory(harness)

    await harness.initialize()
    return harness


async def create_full_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
    use_workflows: bool = True,
    use_user_profiles: bool = True,
    *,
    workspace_root: Optional[Path] = None,
    data_dir: Optional[str] = None,
    start_scheduler: bool = False,
) -> ModelHarness:
    """Create a full-featured harness with **all** subsystems wired.

    Wires, in dependency order:
        1. provider_mesh       (H1) — routing, fallback, circuit breaker, cost
        2. tool_system         (H2) — 5 builtins (read_file, write_file, ...)
        3. agent_framework     (H3) — react / planner / reflective strategies
        4. memory_systems      (H4) — STM + MTM(SQLite) + LTM(vectors)
        5. workflow_scheduler  (H5) — DAG executor + cron/interval/webhook
        6. skill_library       (H6) — 8 builtins (code_review, summarizer, ...)
        7. domain_kit          (H7) — 5 domains + RAG knowledge bases
        8. user_profiles       (H8) — preferences + interaction history

    Args:
        config: Optional HarnessConfig. If None, a default is used.
        models: Optional list of provider configs (overrides config.providers).
        use_workflows: If True (default), wires the workflow scheduler.
        use_user_profiles: If True (default), wires user profiles.
        workspace_root: Root directory for file-based tools. Defaults to cwd.
        data_dir: Root for SQLite/vector/profile storage. Defaults to "data".
        start_scheduler: If True, starts the background scheduler loop.
            Off by default so non-web callers aren't surprised by a loop;
            the web runtime enables it.

    Returns:
        An initialized, fully-wired ModelHarness.
    """
    harness = create_minimal_harness(config=config, models=models)
    # Resolve the data root. Precedence: explicit data_dir arg > the env vars
    # DATA_DIR (the user-facing knob) or HARNESS_DATA_DIR (legacy alias set
    # by the web app) > config default. This keeps one knob (DATA_DIR)
    # controlling all subsystem storage, whether the caller is the web app
    # or a direct script.
    import os as _os
    base = (
        data_dir
        or _os.environ.get("DATA_DIR")
        or _os.environ.get("HARNESS_DATA_DIR")
        or getattr(harness.config, "data_dir", "data")
    )
    # The tool workspace (where agent tools like write_file/create_file land).
    # Precedence: explicit workspace_root arg > the persisted active
    # workspace (<base>/active_workspace.json, set via the web app's
    # workspace switcher) > WORKSPACE_DIR env var > <parent of base>/workspace.
    # The workspace holds USER-generated files
    # (recipes, code, etc.), which are conceptually distinct from the app's
    # internal state under DATA_DIR (memory DBs, schedules, profiles). So we
    # place it as a SIBLING of the data dir, not nested inside it — e.g.
    # DATA_DIR=D:/app/harness-data → workspace=D:/app/workspace. This keeps
    # user files discoverable and separate from internal app data.
    ws_root = _resolve_workspace_root(workspace_root, base)
    ws_root.mkdir(parents=True, exist_ok=True)

    # --- 1. Provider mesh ------------------------------------------------
    from model_harness.mesh import ProviderMesh
    mesh = ProviderMesh(harness=harness)
    harness.use(mesh)
    await mesh.start_health_checks()

    # --- 2. Tool system --------------------------------------------------
    from model_harness.tools import ToolSystem
    ts = ToolSystem(workspace_root=ws_root)
    harness.use(ts)

    from model_harness.validation import register_validation_tools
    register_validation_tools(ts.registry, harness)
    await ts.connect_mcp_servers(harness.config)

    # --- 3. Agent framework ---------------------------------------------
    from model_harness.agents import AgentFramework
    af = AgentFramework(harness=harness, tool_system=ts)
    harness.use(af)

    # --- 4. Memory systems (STM + MTM + LTM) ----------------------------
    # _wire_memory returns the concrete MemoryManager, which skills need
    # directly (SkillExecutor calls manager.recall(), not the facade's
    # retrieve()).
    memory_manager = await _wire_memory(harness, data_dir=base)

    # --- 5. Workflow scheduler ------------------------------------------
    workflow_scheduler = None
    if use_workflows:
        from model_harness.workflow import WorkflowScheduler
        workflow_scheduler = WorkflowScheduler(
            agent_framework=af,
            tool_system=ts,
            memory_manager=harness.memory_systems,
            harness=harness,
            storage_path=str(Path(base) / "schedules"),
        )
        harness.use(workflow_scheduler)
        # Built-in jobs (wiki-update workflow + default weekly schedule,
        # profile-optimize workflow + disabled manual schedule).
        from model_harness.workflow.wiki_job import register_wiki_update_job
        register_wiki_update_job(workflow_scheduler)
        from model_harness.workflow.profile_job import (
            register_profile_optimize_job,
        )
        register_profile_optimize_job(workflow_scheduler)
        from model_harness.workflow.loop_job import register_profile_loop_job
        register_profile_loop_job(workflow_scheduler)
        if start_scheduler:
            # Fire-and-forget: start_scheduler() runs a `while self._running`
            # loop that only returns on stop(), so awaiting it directly would
            # block construction forever. Launch it as a background task and
            # keep a strong reference so it isn't garbage-collected.
            import asyncio as _aio
            sched_task = _aio.ensure_future(
                workflow_scheduler.start_scheduler()
            )
            harness._scheduler_task = sched_task  # keep a strong ref

    # --- 6. Skill library (needs the raw MemoryManager for recall) -------
    from model_harness.skills import SkillLibrary
    lib = SkillLibrary(
        harness=harness,
        tool_system=ts,
        agent_framework=af,
        memory_manager=memory_manager,
        storage_path=str(Path(base) / "skills"),
    )
    harness.use(lib)

    # Model-visible skills (§2.3): register the use_skill tool so the
    # agent can invoke committed skills mid-run. Gated by
    # HarnessConfig.skills_agent_enabled (default True); fail-open.
    from model_harness.skills.agent_tool import register_skill_tool
    register_skill_tool(
        ts, lib,
        enabled=getattr(harness.config, "skills_agent_enabled", True),
    )

    # Subagent delegation (§3.2): the `task` tool lets a running agent
    # spawn one scoped child agent (depth 1, mode-clamped, budget-
    # passed). Gated by HarnessConfig.subagent_tool_enabled (default
    # True); fail-open.
    from model_harness.agents.subagent import register_subagent_tool
    register_subagent_tool(
        ts, af,
        enabled=getattr(harness.config, "subagent_tool_enabled", True),
    )

    # --- 7. Domain kit ---------------------------------------------------
    from model_harness.domains import DomainKit
    # Reuse the embedder created by _wire_memory if present, else None.
    embedder = getattr(memory_manager, "_embedder", None)
    dk = DomainKit(
        harness=harness,
        embedding_provider=embedder,
        kb_base_path=str(Path(base) / "knowledge"),
        # Seed the built-in domains' empty knowledge bases so RAG returns
        # results out of the box (idempotent; no-ops once a KB has content).
        seed_builtin_knowledge=True,
    )
    harness.use(dk)

    # --- 8. User profiles ------------------------------------------------
    if use_user_profiles:
        from model_harness.user_profiles import UserProfiles
        up = UserProfiles(
            profile_storage_path=str(Path(base) / "user_profiles"),
            history_storage_path=str(Path(base) / "user_profiles" / "history"),
        )
        harness.use(up)

    await harness.initialize()
    return harness


async def _wire_memory(
    harness: ModelHarness,
    *,
    data_dir: str = "data",
):
    """Build and plug in the tiered memory subsystem.

    Returns the concrete ``MemoryManager`` (skills call ``recall`` on it
    directly). The ``MemorySystems`` facade is what gets plugged into the
    harness slot (it satisfies ``IMemorySystems``).

    Side effect: stores the shared ``EmbeddingProvider`` on the manager as
    ``_embedder`` so the domain kit can reuse it.
    """
    from model_harness.memory import (
        EmbeddingProvider,
        LTMStore,
        MTMStore,
        MemoryManager,
        MemorySystems,
    )

    cfg = getattr(harness, "config", None)
    embedding_model = getattr(cfg, "embedding_model", "text-embedding-3-small")
    embedding_base_url = getattr(cfg, "embedding_base_url", "") or None
    embedding_key_env = getattr(cfg, "embedding_api_key_env", "OPENAI_API_KEY")
    embedder = EmbeddingProvider(
        remote_model=embedding_model,
        remote_api_key=os.environ.get(embedding_key_env) or None,
        remote_base_url=embedding_base_url,
    )
    if embedder.degraded:
        logger.warning(
            "Memory subsystem starting in DEGRADED embedding mode: "
            "semantic recall will use keyword matching only."
        )
    # EmbeddingProvider exposes ``dim`` (may probe the model). Fall back to
    # 384 (all-MiniLM-L6-v2 / the fallback default) if probing raises.
    try:
        emb_dim = int(getattr(embedder, "dim", 384) or 384)
    except Exception:
        emb_dim = 384
    mtm = MTMStore(
        db_path=str(Path(data_dir) / "memory" / "mtm.db"),
        embedding_provider=embedder,
        embedding_dim=emb_dim,
    )
    ltm = LTMStore(
        storage_path=str(Path(data_dir) / "memory" / "ltm"),
        embedding_provider=embedder,
        summarization_model_id=harness.config.default_model,
        harness=harness,
    )
    manager = MemoryManager(mtm=mtm, ltm=ltm)
    manager._embedder = embedder  # exposed for the domain kit

    facade = MemorySystems(manager=manager)
    # NOTE: ``harness.use()`` cannot auto-detect the memory slot —
    # ``MemorySystems`` exposes ``store``/``retrieve`` but the
    # ``IMemorySystems`` Protocol (and the harness duck-typing fallback)
    # look for ``stm_write``/``mtm_set``/etc. So we assign the slot
    # directly. ``SLOT_NAMES`` documents "memory_systems" as the slot.
    harness.memory_systems = facade
    await facade.initialize()

    # Background embedding warm-up: the local engine's first embed pays
    # the torch import + model load (up to ~90s cold), which used to
    # stall the first query after every restart (2026-08-15 incident).
    # Warm it in a daemon thread at wiring time so the cost lands at
    # startup, not on the first user query. Fail-open; degraded
    # (fallback-only) providers skip it — nothing to warm.
    if not embedder.degraded and not os.environ.get("PYTEST_CURRENT_TEST"):
        import threading

        def _warm():
            try:
                embedder.warm_up()
            except Exception as exc:  # never fatal
                logger.warning(
                    "Embedding warm-up thread failed (non-fatal): %s", exc
                )

        threading.Thread(
            target=_warm, name="embedding-warmup", daemon=True
        ).start()
    return manager


def create_full_harness_sync(
    config: Optional[HarnessConfig] = None,
    **kwargs,
) -> ModelHarness:
    """Synchronous wrapper around :func:`create_full_harness`.

    For callers not running inside an event loop (scripts, REPL). Must not
    be called from within a running loop — use ``await create_full_harness``
    in that case.
    """
    return asyncio.run(create_full_harness(config=config, **kwargs))
