"""
Backward-compatibility shim: re-exports from ``base.py``.

Canonical MemoryStore ABC lives in base.py.
This file exists so imports `from model_harness.memory.store_base import ...`
continue to work.
"""

from model_harness.memory.base import MemoryStore  # noqa: F401

__all__ = ["MemoryStore"]
