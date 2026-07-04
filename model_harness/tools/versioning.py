"""
Tool Version Manager — semantic versioning and migration support.

Supports:
  - Semver parsing and comparison
  - Migration registration for version bumps
  - Argument migration from older versions to current
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

