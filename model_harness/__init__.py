"""
Model Harness — Unified AI Orchestration Layer
===============================================

A middleware layer that sits between your application and AI model providers,
providing orchestration, memory, tools, workflows, scheduling, personalization,
and observability.

Architecture: Monolithic Core (H0-H5, H8) + MCP Satellites (H6, H7)

Quick Start:
    from model_harness import ModelHarness

    harness = ModelHarness()
    print(harness.status())
"""

from __future__ import annotations

__version__ = "1.0.0"
__all__ = [
    "ModelHarness",
    "HarnessConfig",
    "ModelConfig",
    "QueryRequest",
    "QueryResponse",
    "HarnessError",
    "ProviderConfig",
    "ModelCapabilities",
    "Message",
    "MessageRole",
]

# ─── Re-exports ──────────────────────────────────────────────
from model_harness.core.harness import ModelHarness
from model_harness.core.config import (
    HarnessConfig,
    ModelConfig,
    ProviderConfig,
    ModelCapabilities,
    # Provider presets
    DEFAULT_PROVIDER,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    GLM_52_CODE,
    MINIMAX_M3,
    QWEN_37_MAX,
    DEFAULT_PROVIDERS,
)
from model_harness.core.interfaces import (
    QueryRequest,
    QueryResponse,
    Message,
    MessageRole,
    HarnessError,
)
