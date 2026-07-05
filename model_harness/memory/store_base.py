"""
Backward-compatibility shim: re-exports from ``base.py``.

Both ``base`` and ``store_base`` are used across the codebase.
This module ensures all import paths resolve to the same canonical
MemoryStore ABC.

Canonical source: model_harness.memory.base
"""

from model_harness.memory.base import MemoryStore  # noqa: F401

__all__ = ["MemoryStore"]
