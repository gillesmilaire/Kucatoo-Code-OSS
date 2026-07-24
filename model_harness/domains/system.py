"""
DomainKit System — Phase 7

The main facade for Domain Adaptation (H7). Integrates with the
Model Harness by implementing the ``domain_kit`` slot.

Responsibilities:
  - Domain detection (keyword + embedding hybrid)
  - RAG knowledge base management per domain
  - Domain-specific prompt injection
  - Domain-specific model preferences
  - Domain-specific skill auto-loading
  - Integration with H4 (Memory) and H6 (Skills)

Architecture (from MCP-Arc.md):
  - DomainKit is a core module, sits alongside Tool System and Memory.
  - In production, can be deployed as an MCP Resource Server.
  - Knowledge bases (RAG) map to MCP ``resources``.
  - Domain detection maps to an MCP ``tool``.
  - ``ingest_mcp_resources()`` implements the client side: reading MCP
    ``resources`` from a satellite server into a domain knowledge base
    (see model_harness/mcp/).

Slots used in harness:
  - ``domain_kit`` (this module)

Dependencies (optional, injected via harness):
  - H4: ``memory_systems`` (for LTM boost on domain-relevant memories)
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.domains.detector import DomainDetector
from model_harness.domains.dtos import (
    DomainDefinition,
    DomainDetectionResult,
)
from model_harness.domains.knowledge_base import KnowledgeBase as KB
from model_harness.domains.prompt_library import DomainPromptLibrary
from model_harness.domains.registry import DomainRegistry
from model_harness.domains.catalog import (
    BUILTIN_DOMAIN_SEEDS,
    register_builtin_domains,
)

logger = logging.getLogger(__name__)


class DomainKit:
    """Domain Adaptation facade for the Model Harness.

    Provides domain detection, RAG knowledge retrieval, and
    prompt adaptation. Integrates with Phase 4 (Memory) and
    Phase 6 (Skills).

    Args:
        harness: Optional ModelHarness reference for cross-module access.
        embedding_provider: Optional EmbeddingProvider for semantic detection.
        kb_base_path: Base directory for knowledge base persistence.
        load_builtins: If True, register built-in domains on init.
        persist_path: Optional path for domain registry persistence.
        seed_builtin_knowledge: If True, seed each built-in domain's
            knowledge base with a short embedded reference document the
            first time the KB is created and found empty (idempotent —
            never overwrites or duplicates existing content). Defaults
            to False to preserve prior empty-KB behavior.
    """

    def __init__(
        self,
        harness: Any = None,
        embedding_provider: Any = None,
        kb_base_path: str = "knowledge",
        load_builtins: bool = True,
        persist_path: Optional[str] = None,
        seed_builtin_knowledge: bool = False,
    ) -> None:
        self._harness = harness
        self._embedder = embedding_provider
        self._seed_builtin_knowledge = seed_builtin_knowledge

        # Registry (thread-safe domain storage)
        self.registry = DomainRegistry(persist_path=persist_path)

        # Knowledge bases (one per domain)
        self._knowledge_bases: dict[str, KB] = {}
        self._kb_base_path = kb_base_path

        # Detector and prompt library (lazy-initialized after domains)
        self._detector: Optional[DomainDetector] = None
        self._prompt_lib: Optional[DomainPromptLibrary] = None

        # Cache: last detection result per session
        self._detection_cache: dict[str, DomainDetectionResult] = {}

        # Connected MCP clients (server name -> MCPClient), used by
        # ingest_mcp_resources for H7 domain satellites.
        self._mcp_clients: dict[str, Any] = {}

        if load_builtins:
            register_builtin_domains(self.registry, persist=False)
            self._refresh_internals()

    # ------------------------------------------------------------------ #
    # Harness Integration
    # ------------------------------------------------------------------ #

    @property
    def harness(self) -> Any:
        return self._harness

    @harness.setter
    def harness(self, value: Any) -> None:
        self._harness = value

    def set_embedding_provider(self, provider: Any) -> None:
        """Set or replace the embedding provider."""
        self._embedder = provider
        if self._detector:
            self._detector.set_embedding_provider(provider)

    # ------------------------------------------------------------------ #
    # Domain Management
    # ------------------------------------------------------------------ #

    def register_domain(
        self,
        domain: DomainDefinition,
        persist: bool = True,
    ) -> str:
        """Register a custom domain.

        Args:
            domain: DomainDefinition to register.
            persist: If True, persist to YAML.

        Returns:
            Domain ID.

        Note:
            AC-7.25: Custom domain registration via API.
        """
        domain_id = self.registry.register(domain, persist=persist)
        self._refresh_internals()
        return domain_id

    def deregister_domain(self, domain_id: str) -> bool:
        """Remove a domain from the kit.

        Args:
            domain_id: Domain to remove.

        Returns:
            True if removed.
        """
        # Also remove KB if exists
        self._knowledge_bases.pop(domain_id, None)
        result = self.registry.deregister(domain_id)
        self._refresh_internals()
        return result

    def list_domains(self) -> list[str]:
        """List all registered domain IDs."""
        return self.registry.list_domains()

    def get_domain(self, domain_id: str) -> Optional[DomainDefinition]:
        """Get a domain definition by ID."""
        return self.registry.get(domain_id)

    def get_domain_info(self, domain_id: str) -> dict:
        """Get detailed info about a domain including KB stats.

        Args:
            domain_id: Domain identifier.

        Returns:
            Dictionary with domain info and KB stats.
        """
        domain = self.registry.get_required(domain_id)
        kb = self._knowledge_bases.get(domain_id)
        return {
            "id": domain.id,
            "name": domain.name,
            "description": domain.description,
            "keyword_count": len(domain.keywords),
            "has_knowledge_base": kb is not None,
            "kb_size": kb.size if kb else 0,
            "kb_sources": kb.sources if kb else [],
            "preferred_model": domain.preferred_model,
            "temperature": domain.temperature,
            "skills": domain.domain_skills,
        }

    # ------------------------------------------------------------------ #
    # Domain Detection
    # ------------------------------------------------------------------ #

    async def detect_domain(
        self,
        query: str,
        context: Optional[list[str]] = None,
        session_id: Optional[str] = None,
    ) -> DomainDetectionResult:
        """Detect the domain for a query.

        Args:
            query: User query text.
            context: Optional prior conversation context.
            session_id: Optional session for caching.

        Returns:
            DomainDetectionResult with domain, confidence, all scores.

        Note:
            AC-7.1: Domain detected within 2 messages in conversation.
            AC-7.5: Detection latency < 50ms (keyword path only).
        """
        if self._detector is None:
            self._refresh_internals()

        result = await self._detector.detect(query, context=context)

        # Cache for session
        if session_id:
            self._detection_cache[session_id] = result

        return result

    def get_cached_detection(
        self, session_id: str
    ) -> Optional[DomainDetectionResult]:
        """Get the last detection result for a session.

        Args:
            session_id: Session identifier.

        Returns:
            Cached result or None.
        """
        return self._detection_cache.get(session_id)

    def clear_detection_cache(self, session_id: Optional[str] = None) -> None:
        """Clear detection cache.

        Args:
            session_id: If None, clear all cached detections.
        """
        if session_id:
            self._detection_cache.pop(session_id, None)
        else:
            self._detection_cache.clear()

    # ------------------------------------------------------------------ #
    # Knowledge Base Operations
    # ------------------------------------------------------------------ #

    def get_knowledge_base(self, domain_id: str) -> KB:
        """Get or create a knowledge base for a domain.

        Args:
            domain_id: Domain identifier.

        Returns:
            KnowledgeBase for the domain.

        Raises:
            DomainNotFoundError: If domain is not registered.
        """
        # Verify domain exists
        self.registry.get_required(domain_id)

        if domain_id not in self._knowledge_bases:
            domain = self.registry.get(domain_id)
            kb = KB(
                domain_id=domain_id,
                base_path=self._kb_base_path,
                embedding_provider=self._embedder,
                chunk_size=domain.chunk_size if domain else 512,
                chunk_overlap=domain.chunk_overlap if domain else 64,
            )
            # Seed built-in domains with reference docs when enabled and
            # the KB is empty (idempotent — seed_documents no-ops on a
            # non-empty KB).
            if self._seed_builtin_knowledge:
                seeds = BUILTIN_DOMAIN_SEEDS.get(domain_id)
                if seeds:
                    added = kb.seed_documents(seeds)
                    if added:
                        logger.info(
                            "Seeded %d chunks into built-in domain '%s'",
                            added, domain_id,
                        )
            self._knowledge_bases[domain_id] = kb

        return self._knowledge_bases[domain_id]

    async def ingest_document(
        self,
        domain_id: str,
        filepath: str,
    ) -> int:
        """Ingest a document into a domain's knowledge base.

        Args:
            domain_id: Domain to ingest into.
            filepath: File to ingest.

        Returns:
            Number of chunks added.

        Note:
            AC-7.11: Document retrievable within 5s of ingestion.
        """
        kb = self.get_knowledge_base(domain_id)
        return await kb.ingest(filepath)

    async def ingest_directory(
        self,
        domain_id: str,
        directory: str,
    ) -> int:
        """Ingest a directory of documents into a domain's KB.

        Args:
            domain_id: Domain to ingest into.
            directory: Directory path.

        Returns:
            Total chunks added.

        Note:
            AC-7.12: ``ingest_directory("./docs/")`` indexes all files.
        """
        kb = self.get_knowledge_base(domain_id)
        return await kb.ingest_directory(directory)

    async def ingest_mcp_resources(
        self,
        domain_id: str,
        server: Any,
        *,
        uri_substring: str = "",
        max_resources: int = 100,
    ) -> int:
        """Ingest an MCP satellite's resources into a domain's KB (H7).

        Connects to the MCP server (or reuses a connected MCPClient),
        lists its resources, reads each one's text, and seeds the
        domain's knowledge base (MCP-Arc.md: domain knowledge bases map
        to MCP ``resources``). Opt-in and fail-open: any MCP failure
        logs a warning and returns 0.

        Args:
            domain_id: Domain to ingest into (must be registered).
            server: MCPServerConfig to connect to, or an
                already-connected MCPClient. Config-based connections
                are cached for the DomainKit's lifetime.
            uri_substring: If given, only resources whose URI contains
                this substring are ingested.
            max_resources: Safety cap on resources read per call.

        Returns:
            Number of chunks added (0 on any MCP failure).

        Raises:
            DomainNotFoundError: If domain is not registered.
        """
        # Validate the domain first — a bad domain_id is a caller bug,
        # not an MCP failure, so it must not be swallowed.
        kb = self.get_knowledge_base(domain_id)

        try:
            client = await self._get_mcp_client(server)
            if client is None:
                return 0
            resources = await client.list_resources()
            docs: list[str] = []
            for resource in resources[: max(0, max_resources)]:
                if uri_substring and uri_substring not in resource.uri:
                    continue
                text = await client.read_resource(resource.uri)
                if text.strip():
                    docs.append(text)
            if not docs:
                return 0
            added = kb.seed_documents(
                docs, source_prefix=f"mcp:{client.name}"
            )
            logger.info(
                "Ingested %d MCP resource chunk(s) from '%s' into "
                "domain '%s'",
                added, client.name, domain_id,
            )
            return added
        except Exception as exc:
            logger.warning(
                "MCP resource ingest for domain '%s' failed "
                "(fail-open): %s",
                domain_id, exc,
            )
            return 0

    async def _get_mcp_client(self, server: Any) -> Any:
        """Resolve an MCPServerConfig/MCPClient to a connected client.

        Returns None (fail-open) when the server cannot be reached.
        """
        from model_harness.mcp.client import MCPClient

        if isinstance(server, MCPClient):
            return server if server.connected else None

        name = getattr(server, "name", "") or "mcp"
        client = self._mcp_clients.get(name)
        if client is not None and client.connected:
            return client

        client = MCPClient(
            name=name,
            command=getattr(server, "command", ""),
            args=list(getattr(server, "args", []) or []),
            env=dict(getattr(server, "env", {}) or {}),
            timeout_sec=float(getattr(server, "timeout_sec", 30.0)),
        )
        try:
            await client.connect()
        except Exception as exc:
            logger.warning(
                "MCP server '%s' unavailable (fail-open): %s", name, exc,
            )
            try:
                await client.close()
            except Exception:
                pass
            return None
        self._mcp_clients[name] = client
        return client

    async def query_knowledge(
        self,
        domain_id: str,
        query: str,
        top_k: int = 5,
        min_score: float = 0.5,
    ) -> list[tuple[Any, float]]:
        """Query a domain's knowledge base.

        Args:
            domain_id: Domain to query.
            query: Search query.
            top_k: Max results.
            min_score: Minimum relevance score.

        Returns:
            List of (chunk, score) tuples.

        Raises:
            DomainNotFoundError: If domain not registered.
        """
        kb = self.get_knowledge_base(domain_id)
        return await kb.query(query, top_k=top_k, min_score=min_score)

    # ------------------------------------------------------------------ #
    # Prompt Adaptation
    # ------------------------------------------------------------------ #

    def get_domain_prompt(
        self,
        domain_id: str,
        query: Optional[str] = None,
        confidence: float = 0.0,
        include_footer: bool = True,
    ) -> str:
        """Get the domain-specific system prompt.

        Args:
            domain_id: Domain identifier.
            query: Optional query for budget calculation.
            confidence: Detection confidence.
            include_footer: Whether to include domain indicator footer.

        Returns:
            System prompt string.
        """
        if self._prompt_lib is None:
            self._refresh_internals()
        return self._prompt_lib.get_system_prompt(
            domain_id,
            query=query,
            confidence=confidence,
            include_footer=include_footer,
        )

    def get_merged_prompt(
        self,
        domain_ids: list[str],
        confidences: Optional[dict[str, float]] = None,
        query: Optional[str] = None,
    ) -> str:
        """Get merged prompts for multi-domain detection.

        Args:
            domain_ids: List of domain IDs.
            confidences: Confidence scores per domain.
            query: Optional query.

        Returns:
            Merged prompt string.
        """
        if self._prompt_lib is None:
            self._refresh_internals()
        return self._prompt_lib.merge_prompts(
            domain_ids,
            confidences=confidences,
            query=query,
        )

    async def get_prompt_context(
        self,
        domain_id: str,
        query: str,
        max_chunks: int = 3,
        min_score: float = 0.5,
    ) -> str:
        """Get RAG-augmented context for a prompt.

        Combines domain system prompt + retrieved knowledge context.

        Args:
            domain_id: Domain identifier.
            query: User query.
            max_chunks: Maximum chunks to include.
            min_score: Minimum relevance threshold.

        Returns:
            RAG context string (may be empty if no results).
        """
        kb = self.get_knowledge_base(domain_id)
        return await kb.augment_prompt(
            query,
            max_chunks=max_chunks,
            min_score=min_score,
        )

    def sanitize_input(self, text: str) -> str:
        """Sanitize user input for safe prompt inclusion.

        Delegates to DomainPromptLibrary.sanitize_input.
        """
        if self._prompt_lib is None:
            self._refresh_internals()
        return self._prompt_lib.sanitize_input(text)

    def check_injection(self, text: str) -> bool:
        """Check if text contains prompt injection patterns."""
        if self._prompt_lib is None:
            self._refresh_internals()
        return self._prompt_lib.check_injection(text)

    # ------------------------------------------------------------------ #
    # Model & Skill Preferences
    # ------------------------------------------------------------------ #

    def get_model_preferences(
        self, domain_id: str
    ) -> dict[str, Any]:
        """Get model preferences for a domain.

        Args:
            domain_id: Domain identifier.

        Returns:
            Dict with ``preferred_model`` and ``temperature``.
        """
        domain = self.registry.get_required(domain_id)
        return {
            "preferred_model": domain.preferred_model,
            "temperature": domain.temperature,
        }

    def get_domain_skills(self, domain_id: str) -> list[str]:
        """Get skill IDs associated with a domain.

        Args:
            domain_id: Domain identifier.

        Returns:
            List of skill IDs.
        """
        domain = self.registry.get_required(domain_id)
        return list(domain.domain_skills)

    # ------------------------------------------------------------------ #
    # Query Pipeline (high-level)
    # ------------------------------------------------------------------ #

    async def adapt_query(
        self,
        query: str,
        session_id: Optional[str] = None,
        context: Optional[list[str]] = None,
        include_rag: bool = True,
        include_skills: bool = True,
    ) -> dict[str, Any]:
        """Full domain adaptation pipeline for a query.

        This is the main entry point for domain-aware query processing.
        It detects the domain, retrieves knowledge, builds the prompt,
        and returns all domain-specific context.

        Args:
            query: User query.
            session_id: Optional session ID for caching.
            context: Optional conversation context.
            include_rag: If True, retrieve RAG context.
            include_skills: If True, gather domain skills.

        Returns:
            Dictionary with keys:
              - ``domain_id``: Detected domain or None
              - ``confidence``: Detection confidence
              - ``system_prompt``: Domain-specific system prompt
              - ``rag_context``: RAG-retrieved context (if include_rag)
              - ``skills``: Domain skill IDs (if include_skills)
              - ``model_preferences``: Preferred model + temperature
              - ``all_scores``: All domain scores

        Note:
            This method does NOT call the model — it prepares the
            domain-adapted context. The caller (harness/agent) is
            responsible for executing the query.
        """
        # 1. Detect domain
        detection = await self.detect_domain(
            query, context=context, session_id=session_id,
        )

        result: dict[str, Any] = {
            "domain_id": detection.domain_id,
            "confidence": detection.confidence,
            "system_prompt": "",
            "rag_context": "",
            "skills": [],
            "model_preferences": {},
            "all_scores": detection.all_scores,
        }

        if detection.domain_id is None:
            return result

        domain_id = detection.domain_id

        # 2. Build domain-specific system prompt
        result["system_prompt"] = self.get_domain_prompt(
            domain_id,
            query=query,
            confidence=detection.confidence,
        )

        # 3. Retrieve RAG context
        if include_rag:
            try:
                result["rag_context"] = await self.get_prompt_context(
                    domain_id, query,
                )
            except Exception as e:
                logger.debug("RAG retrieval failed for %s: %s", domain_id, e)

        # 4. Gather domain skills
        if include_skills:
            result["skills"] = self.get_domain_skills(domain_id)

        # 5. Model preferences
        result["model_preferences"] = self.get_model_preferences(domain_id)

        return result

    # ------------------------------------------------------------------ #
    # Status & Introspection
    # ------------------------------------------------------------------ #

    def status(self) -> dict[str, Any]:
        """Return the status of the DomainKit."""
        kb_stats = {}
        for domain_id, kb in self._knowledge_bases.items():
            kb_stats[domain_id] = {
                "size": kb.size,
                "sources": len(kb.sources),
            }

        return {
            "domain_count": self.registry.count(),
            "domains": self.list_domains(),
            "knowledge_bases": kb_stats,
            "has_embedder": self._embedder is not None,
            "detection_cache_size": len(self._detection_cache),
        }

    def __repr__(self) -> str:
        return (
            f"DomainKit(domains={self.registry.count()}, "
            f"knowledge_bases={len(self._knowledge_bases)}, "
            f"embedder={'yes' if self._embedder else 'no'})"
        )

    # ------------------------------------------------------------------ #
    # Internal
    # ------------------------------------------------------------------ #

    def _refresh_internals(self) -> None:
        """Rebuild detector and prompt library from current registry."""
        all_domains = self.registry.all_domains()
        self._detector = DomainDetector(
            domains=all_domains,
            embedding_provider=self._embedder,
        )
        self._prompt_lib = DomainPromptLibrary(domains=all_domains)
