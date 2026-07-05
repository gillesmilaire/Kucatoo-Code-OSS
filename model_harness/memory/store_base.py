"""
Compatibility shim — re-exports from base.py.

The canonical MemoryStore ABC lives in base.py.
This module exists for backwards compatibility.
"""

from model_harness.memory.base import MemoryStore

__all__ = ["MemoryStore"]
