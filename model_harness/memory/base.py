"""
Backwards-compatibility shim that re-exports from store_base.py.

Canonical MemoryStore ABC is in store_base.py.
This file exists so existing imports using ``from model_harness.memory.base
import ...`` continue to work.
"""

from model_harness.memory.store_base import MemoryStore  # noqa: F401

__all__ = ["MemoryStore"]
