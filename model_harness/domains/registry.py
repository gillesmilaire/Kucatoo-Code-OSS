"""
Domain Registry — Phase 7

Thread-safe registry for domain definitions. Supports registration,
deregistration, search, and persistence to YAML.

Implements:
  - AC-7.1 through AC-7.4: domain CRUD operations
  - AC-7.25: Custom domain registration via API
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Optional

from model_harness.domains.dtos import (
    DomainDefinition,
    DomainError,
    DomainNotFoundError,
)

logger = logging.getLogger(__name__)


class DomainRegistry:
    """Thread-safe registry of domain definitions.

    Supports:
      - register(domain)        → add or update a domain
      - deregister(domain_id)   → remove a domain
      - get(domain_id)          → retrieve a domain
      - search(query)           → find domains by keyword/text
      - list_domains()          → list all domain IDs

    Args:
        persist_path: Optional path for YAML persistence. If set,
                      domains are auto-saved on register/deregister.
    """

    def __init__(
        self,
        persist_path: Optional[str] = None,
    ) -> None:
        self._domains: dict[str, DomainDefinition] = {}
        self._persist_path = persist_path
        self._lock = threading.RLock()

        if persist_path:
            self._load_persisted()

    # ------------------------------------------------------------------ #
    # CRUD Operations
    # ------------------------------------------------------------------ #

    def register(
        self,
        domain: DomainDefinition,
        persist: bool = True,
    ) -> str:
        """Register a domain definition.

        Args:
            domain: The DomainDefinition to register.
            persist: If True and persist_path is set, save to disk.

        Returns:
            The domain ID.

        Raises:
            DomainError: If domain.id is empty.
        """
        if not domain.id:
            raise DomainError(
                code="INVALID_DOMAIN",
                message="Domain ID cannot be empty",
            )

        with self._lock:
            self._domains[domain.id] = domain
            if persist and self._persist_path:
                self._persist()
            logger.info("Registered domain '%s'", domain.id)

        return domain.id

    def deregister(self, domain_id: str, persist: bool = True) -> bool:
        """Remove a domain from the registry.

        Args:
            domain_id: ID of the domain to remove.
            persist: If True and persist_path is set, save to disk.

        Returns:
            True if removed, False if not found.
        """
        with self._lock:
            if domain_id not in self._domains:
                return False
            del self._domains[domain_id]
            if persist and self._persist_path:
                self._persist()
            logger.info("Deregistered domain '%s'", domain_id)

        return True

    def get(self, domain_id: str) -> Optional[DomainDefinition]:
        """Get a domain by ID.

        Args:
            domain_id: Domain identifier.

        Returns:
            DomainDefinition or None.
        """
        with self._lock:
            return self._domains.get(domain_id)

    def get_required(self, domain_id: str) -> DomainDefinition:
        """Get a domain by ID, raising if not found.

        Raises:
            DomainNotFoundError: If domain is not registered.
        """
        domain = self.get(domain_id)
        if domain is None:
            raise DomainNotFoundError(domain_id)
        return domain

    def list_domains(self) -> list[str]:
        """List all registered domain IDs.

        Returns:
            Sorted list of domain IDs.
        """
        with self._lock:
            return sorted(self._domains.keys())

    def all_domains(self) -> dict[str, DomainDefinition]:
        """Return all registered domains as a dict.

        Returns:
            Dictionary of domain_id → DomainDefinition.
        """
        with self._lock:
            return dict(self._domains)

    def search(
        self,
        query: str,
        limit: int = 10,
    ) -> list[tuple[str, float]]:
        """Search domains by keyword or text match.

        Scores each domain against the query using keyword overlap
        and name/description substring matching.

        Args:
            query: Search text.
            limit: Maximum results.

        Returns:
            List of (domain_id, score) tuples sorted by score desc.
        """
        with self._lock:
            results: list[tuple[str, float]] = []
            query_lower = query.lower()
            query_terms = set(query_lower.split())

            for domain_id, domain in self._domains.items():
                score = 0.0

                # Keyword match
                if domain.keywords:
                    for kw in domain.keywords:
                        if kw.lower() in query_lower:
                            score += 3.0
                    domain_kw_terms = {kw.lower() for kw in domain.keywords}
                    overlap = len(query_terms & domain_kw_terms)
                    if overlap:
                        score += overlap * 2.0

                # Name match
                if domain.name and domain.name.lower() in query_lower:
                    score += 5.0
                elif domain.name and any(
                    word in query_lower for word in domain.name.lower().split()
                ):
                    score += 2.0

                # Description match
                if domain.description:
                    desc_lower = domain.description.lower()
                    for term in query_terms:
                        if term in desc_lower:
                            score += 1.0

                if score > 0:
                    results.append((domain_id, score))

            results.sort(key=lambda x: x[1], reverse=True)
            return results[:limit]

    def count(self) -> int:
        """Number of registered domains."""
        with self._lock:
            return len(self._domains)

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def _persist(self) -> None:
        """Save all domains to YAML."""
        if not self._persist_path:
            return

        try:
            import yaml
        except ImportError:
            logger.warning("PyYAML not available, skipping persist")
            return

        raw: dict[str, Any] = {"domains": {}}
        for domain_id, domain in self._domains.items():
            raw["domains"][domain_id] = domain.to_dict()

        Path(self._persist_path).write_text(
            yaml.dump(raw, default_flow_style=False, sort_keys=False),
            encoding="utf-8",
        )
        logger.debug("Persisted %d domains to %s", len(self._domains), self._persist_path)

    def _load_persisted(self) -> None:
        """Load domains from persisted YAML."""
        if not self._persist_path:
            return
        path = Path(self._persist_path)
        if not path.exists():
            return

        try:
            import yaml
        except ImportError:
            logger.warning("PyYAML not available, skipping load")
            return

        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not raw or "domains" not in raw:
                return
            for domain_id, data in raw["domains"].items():
                self._domains[domain_id] = DomainDefinition.from_dict(data)
            logger.info(
                "Loaded %d domains from %s",
                len(self._domains), self._persist_path,
            )
        except Exception as e:
            logger.warning("Failed to load persisted domains: %s", e)
