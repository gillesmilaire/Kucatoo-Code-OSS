"""
Content-compliance guards for the Model Harness.

Pre-prompt / post-response LLM I/O scanning ported from the source app's
``app/guards/`` package:

- ``taxonomy`` — canonical categories + provider label mappers
- ``base`` — GuardProvider ABC, GuardResult, GuardStage, Decision
- ``denylist`` — LocalDenyListProvider (in-process regex Tier-1 filter)
- ``circuit_breaker`` — per-provider breaker (CLOSED/OPEN/HALF_OPEN)
- ``policy`` — PolicyEngine + decision matrix + severity collapse
- ``pipeline`` — GuardPipeline orchestration + tool policy hook glue
- ``incidents`` — GuardIncidentLog (JSONL) + build_summary/resolve_window
- ``runtime`` — process-level GuardRuntime singleton for the web layer

Dropped from the source (see the module docstrings for details):
``groq_guard.py`` / ``qwen_guard.py`` (external HTTP guard APIs + secrets),
``factory.py`` (DB workspace-profile routing / CompositeProvider),
``language.py``, and all SQLAlchemy/Flask/SystemSettings/Workspace coupling
(DB denylist rules, kill-switch, workspace overrides, GuardEvent
persistence, YAML policy loading).
"""
from model_harness.guards.base import (
    Decision,
    GuardProvider,
    GuardResult,
    GuardStage,
)
from model_harness.guards.circuit_breaker import CircuitBreaker
from model_harness.guards.denylist import LocalDenyListProvider
from model_harness.guards.incidents import (
    GuardIncidentLog,
    build_summary,
    resolve_window,
)
from model_harness.guards.pipeline import (
    GuardPipeline,
    GuardVerdict,
    make_tool_policy_hook,
)
from model_harness.guards.policy import (
    DEFAULT_DECISION_MATRIX,
    PolicyEngine,
    PolicyOutcome,
    Tier,
)
from model_harness.guards.runtime import (
    GuardRuntime,
    get_guard_runtime,
    set_guard_runtime,
)
from model_harness.guards.taxonomy import (
    CATEGORY_DESCRIPTIONS,
    CanonicalCategory,
)

__all__ = [
    "GuardStage",
    "Decision",
    "GuardResult",
    "GuardProvider",
    "CanonicalCategory",
    "CATEGORY_DESCRIPTIONS",
    "Tier",
    "PolicyOutcome",
    "PolicyEngine",
    "DEFAULT_DECISION_MATRIX",
    "LocalDenyListProvider",
    "CircuitBreaker",
    "GuardPipeline",
    "GuardVerdict",
    "make_tool_policy_hook",
    "GuardIncidentLog",
    "build_summary",
    "resolve_window",
    "GuardRuntime",
    "get_guard_runtime",
    "set_guard_runtime",
]
