"""
Base module for Memory Systems (Phase 4).

This is the canonical import path for the MemoryStore ABC.
Re-exports from store_base.py for backward compatibility.
"""

from model_harness.memory.store_base import MemoryStore

__all__ = ["MemoryStore"]
