"""
Domain Config Loader — Phase 7

Loads domain configurations from YAML files and converts them
into DomainDefinition objects.

Supports the YAML schema defined in the Phase 7 PRD (section 3.5):

    domains:
      software_engineering:
        name: "Software Engineering"
        detection:
          keywords: [...]
          threshold: 0.7
        knowledge:
          sources: [...]
          chunk_size: 512
        prompt:
          system_template: |
            ...
        models:
          preferred: "deepseek-v4-pro"
          temperature: 0.2
        skills: [...]
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from model_harness.domains.dtos import (
    DomainConfig,
    DomainDefinition,
    build_domain_from_config,
)

logger = logging.getLogger(__name__)


def load_domain_config(
    filepath: str,
) -> dict[str, DomainDefinition]:
    """Load domain definitions from a YAML file.

    Args:
        filepath: Path to the YAML configuration file.

    Returns:
        Dictionary of domain_id → DomainDefinition.

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If YAML is malformed or missing required fields.
    """
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"Domain config file not found: {filepath}")

    # Read YAML
    try:
        import yaml
    except ImportError:
        raise ImportError(
            "PyYAML is required for domain config loading. "
            "Install with: pip install pyyaml"
        )

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not raw or "domains" not in raw:
        raise ValueError(
            f"Config file must have a 'domains' section: {filepath}"
        )

    domains: dict[str, DomainDefinition] = {}

    for domain_id, domain_data in raw["domains"].items():
        if not isinstance(domain_data, dict):
            logger.warning("Skipping malformed domain entry: %s", domain_id)
            continue

        config = DomainConfig.from_dict(domain_data)
        domain_def = build_domain_from_config(domain_id, config)
        domains[domain_id] = domain_def

        logger.info(
            "Loaded domain '%s' (%s): %d keywords, model=%s",
            domain_id, domain_def.name, len(domain_def.keywords),
            domain_def.preferred_model,
        )

    return domains


def load_domain_config_from_dict(
    data: dict,
) -> dict[str, DomainDefinition]:
    """Load domain definitions from a Python dict (already parsed).

    Args:
        data: Dict with a ``domains`` key containing domain configs.

    Returns:
        Dictionary of domain_id → DomainDefinition.
    """
    if "domains" not in data:
        raise ValueError("Config must have a 'domains' section")

    domains: dict[str, DomainDefinition] = {}
    for domain_id, domain_data in data["domains"].items():
        config = DomainConfig.from_dict(domain_data)
        domains[domain_id] = build_domain_from_config(domain_id, config)
    return domains


def save_domain_config(
    domains: dict[str, DomainDefinition],
    filepath: str,
) -> None:
    """Save domain definitions to a YAML file.

    Args:
        domains: Dictionary of domain_id → DomainDefinition.
        filepath: Output file path.
    """
    try:
        import yaml
    except ImportError:
        raise ImportError("PyYAML required for saving domain config")

    raw: dict[str, Any] = {"domains": {}}
    for domain_id, domain in domains.items():
        raw["domains"][domain_id] = {
            "name": domain.name,
            "description": domain.description,
            "detection": {
                "keywords": domain.keywords,
                "threshold": domain.embedding_threshold,
            },
            "knowledge": {
                "sources": [],
                "chunk_size": domain.chunk_size,
                "chunk_overlap": domain.chunk_overlap,
            },
            "prompt": {
                "system_template": domain.system_prompt_template,
                "constraint_rules": domain.constraint_rules,
            },
            "models": {
                "preferred": domain.preferred_model,
                "temperature": domain.temperature,
            },
            "skills": domain.domain_skills,
        }

    Path(filepath).write_text(
        yaml.dump(raw, default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )
