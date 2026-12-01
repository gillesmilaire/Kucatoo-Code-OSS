"""Trusted caller policy for generic skill execution.

Skill YAML, rendered arguments, runbook text, and model parameters never
construct this object.  It is built by the server or from the actual parent
agent and is passed unchanged through composite recursion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class SkillCallerContext:
    """Server-authoritative capabilities and identity for one skill call.

    ``allowed_tools=None`` represents an explicitly unrestricted ordinary
    caller.  A frozenset (including an empty one) is an exact allowlist.
    Confirmation is deliberately opt-in for callers without a parent agent.
    """

    mode: Any = None
    allowed_tools: Optional[frozenset[str]] = None
    auto_confirm_tools: bool = False
    tool_system: Any = None
    parent_tool_invoker: Any = None
    agent_configurator: Optional[Callable[[Any], None]] = None

    principal: str = ""
    clerk_user_id: str = ""
    user_id: str = ""
    session_id: Optional[str] = None
    run_id: str = ""
    production_identity: Optional[dict] = None
    clerk_email: str = ""
    is_operator: bool = False

    confirmation_handler: Any = None
    production_confirmation_handler: Any = None
    question_handler: Any = None
    tool_gate_handler: Any = None
    mode_escalation_handler: Any = None
    step_gate_handler: Any = None

    memory_recall_enabled: bool = True
    memory_write_enabled: bool = True
    memory_recall_top_k: int = 5
    domain_context_enabled: Optional[bool] = None
    provenance_hook: Any = None

    def __post_init__(self) -> None:
        if self.allowed_tools is not None and not isinstance(
            self.allowed_tools, frozenset
        ):
            object.__setattr__(
                self, "allowed_tools", frozenset(self.allowed_tools)
            )

    @property
    def caller_mode(self) -> Any:
        return self.mode

    @property
    def auto_confirm(self) -> bool:
        return self.auto_confirm_tools

    @property
    def parent_agent(self) -> Any:
        return self.parent_tool_invoker

    @classmethod
    def from_parent_agent(
        cls,
        parent: Any,
        *,
        tool_system: Any = None,
        agent_configurator: Optional[Callable[[Any], None]] = None,
        provenance_hook: Any = None,
    ) -> "SkillCallerContext":
        """Capture the actual parent's capabilities without broadening them."""
        identity = getattr(parent, "production_identity", None)
        return cls(
            mode=getattr(parent, "mode", None),
            allowed_tools=getattr(parent, "allowed_tools", None),
            auto_confirm_tools=bool(
                getattr(parent, "auto_confirm_tools", False)
            ),
            tool_system=(
                getattr(parent, "tool_system", None)
                if tool_system is None
                else tool_system
            ),
            parent_tool_invoker=parent,
            agent_configurator=(
                agent_configurator
                if agent_configurator is not None
                else getattr(parent, "skill_agent_configurator", None)
            ),
            principal=getattr(parent, "principal", "") or "",
            clerk_user_id=(
                (identity or {}).get("clerk_user_id", "")
                or getattr(parent, "clerk_user_id", "")
                or ""
            ),
            user_id=getattr(parent, "user_id", "") or "",
            session_id=getattr(parent, "session_id", None),
            run_id=getattr(parent, "run_id", "") or "",
            production_identity=(
                dict(identity) if isinstance(identity, dict) else None
            ),
            clerk_email=getattr(parent, "clerk_email", "") or "",
            is_operator=bool(getattr(parent, "is_operator", False)),
            confirmation_handler=getattr(parent, "confirmation_handler", None),
            production_confirmation_handler=getattr(
                parent, "production_confirmation_handler", None
            ),
            question_handler=getattr(parent, "question_handler", None),
            tool_gate_handler=getattr(parent, "tool_gate_handler", None),
            mode_escalation_handler=getattr(
                parent, "mode_escalation_handler", None
            ),
            step_gate_handler=getattr(parent, "step_gate_handler", None),
            memory_recall_enabled=bool(
                getattr(parent, "memory_recall_enabled", True)
            ),
            memory_write_enabled=bool(
                getattr(parent, "memory_write_enabled", True)
            ),
            memory_recall_top_k=int(
                getattr(parent, "memory_recall_top_k", 5) or 5
            ),
            domain_context_enabled=getattr(
                parent, "domain_context_enabled", None
            ),
            provenance_hook=(
                provenance_hook
                if provenance_hook is not None
                else getattr(parent, "provenance_hook", None)
            ),
        )

    @classmethod
    def for_tool_system(
        cls,
        tool_system: Any,
        **kwargs: Any,
    ) -> "SkillCallerContext":
        """Build an explicit standalone policy; confirmation defaults False."""
        kwargs.setdefault("auto_confirm_tools", False)
        return cls(tool_system=tool_system, **kwargs)

    def configure_child_agent(self, agent: Any) -> None:
        """Copy caller-owned callbacks and identity onto an AGENT-skill child."""
        for name in (
            "confirmation_handler",
            "production_confirmation_handler",
            "question_handler",
            "tool_gate_handler",
            "mode_escalation_handler",
            "step_gate_handler",
            "principal",
            "session_id",
            "run_id",
            "clerk_email",
            "is_operator",
        ):
            setattr(agent, name, getattr(self, name))
        if self.production_identity is not None:
            agent.production_identity = dict(self.production_identity)
        if self.user_id:
            agent.user_id = self.user_id
        if self.agent_configurator is not None:
            self.agent_configurator(agent)

    def record_provenance(self, event: str, **payload: Any) -> Any:
        """Emit trusted audit provenance and return its persisted correlation ID."""
        if self.provenance_hook is not None:
            return self.provenance_hook(event, payload)
        return None


@dataclass(frozen=True)
class SkillExecutionPolicy(SkillCallerContext):
    """Execution policy accepted by ``SkillExecutor``/``SkillLibrary``."""

    @classmethod
    def current(cls, tool_system: Any = None) -> "SkillExecutionPolicy":
        """Resolve from the in-flight parent, or use a safe standalone policy."""
        from model_harness.agents.subagent import current_parent_agent

        parent = current_parent_agent.get()
        if parent is not None:
            # The parent's actual system is authoritative; a library/global
            # system must never replace a dedicated production tool gate.
            return cls.from_parent_agent(parent)
        return cls.for_tool_system(tool_system)


__all__ = ["SkillCallerContext", "SkillExecutionPolicy"]
