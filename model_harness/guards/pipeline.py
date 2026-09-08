"""
Guard pipeline — orchestrates pre-prompt and post-response scans.

Ported from the source app's ``app/guards/pipeline.py`` as an injectable
``GuardPipeline`` class (the source used a module-level
``run_guard_pipeline`` function with DB persistence and Flask/SystemSettings
coupling).

Semantics preserved from the source:
- Providers run serially via ``scan_safely``.
- Breaker-eligible = ``provider_id != 'local_denylist'``; when the breaker
  is OPEN the provider is NOT called and an ERROR result with
  ``error='circuit_breaker_open'`` is synthesised instead.
- Breaker ``record_success`` / ``record_error`` are driven by each result.
- The policy engine collapses results into one ``PolicyOutcome``;
  ``blocked = decision in (HARD_BLOCK, SOFT_BLOCK)``.

Not ported: DB GuardEvent persistence (replaced by the JSONL incident
log), the global/per-workspace kill-switch, the GuardProviderFactory
workspace routing, and the Groq provider env-var probing. Dropped source
modules: ``groq_guard.py`` / ``qwen_guard.py`` (external HTTP guard APIs
+ secrets) and ``factory.py`` (CompositeProvider) — re-add when a second
provider exists.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Union

from model_harness.guards.base import (
    Decision,
    GuardProvider,
    GuardResult,
    GuardStage,
)
from model_harness.guards.circuit_breaker import CircuitBreaker
from model_harness.guards.incidents import GuardIncidentLog
from model_harness.guards.policy import PolicyEngine, PolicyOutcome

logger = logging.getLogger(__name__)


@dataclass
class GuardVerdict:
    """What the caller needs to decide whether to proceed."""
    blocked: bool
    decision: Decision
    user_message: Optional[str]
    outcome: PolicyOutcome


class GuardPipeline:
    """
    Orchestrates guard providers -> policy engine -> incident log.

    Args:
        providers: GuardProvider instances, run serially in order.
        policy_engine: Defaults to ``PolicyEngine(fail_open=True)``.
        breaker: Optional per-provider circuit breaker. When None, no
            breaker logic is applied.
        incident_log: Optional GuardIncidentLog sink. When set, outcomes
            worth persisting (``outcome.should_persist``) are appended as
            ``kind="guard_event"`` entries. Logging never raises.
    """

    def __init__(
        self,
        providers: List[GuardProvider],
        policy_engine: Optional[PolicyEngine] = None,
        breaker: Optional[CircuitBreaker] = None,
        incident_log: Optional[GuardIncidentLog] = None,
    ) -> None:
        self.providers = list(providers)
        self.policy_engine = policy_engine or PolicyEngine(fail_open=True)
        self.breaker = breaker
        self.incident_log = incident_log

    def run(
        self,
        stage: Union[GuardStage, str],
        text: str,
        prompt: Optional[str] = None,
        context: Optional[Dict] = None,
    ) -> GuardVerdict:
        """Run all providers against *text* and return the verdict.

        Args:
            stage: GuardStage (or its string value) — pre_prompt or
                post_response.
            text: For PRE_PROMPT the user prompt; for POST_RESPONSE the
                model output.
            prompt: Original prompt (post-response scans only).
            context: Optional dict passed through to providers.
        """
        guard_stage = stage if isinstance(stage, GuardStage) else GuardStage(stage)
        results: List[GuardResult] = []

        # --- Run providers ---------------------------------------------
        # Serial execution, as in the source. LocalDenyListProvider never
        # fails in practice and bears no network cost, so we never trip
        # the breaker on it. Any other provider is breaker-eligible.
        for provider in self.providers:
            pid = provider.provider_id
            breaker_eligible = self.breaker is not None and pid != "local_denylist"

            if breaker_eligible and not self.breaker.allow(pid):
                # Breaker is OPEN — short-circuit without hitting the provider.
                logger.info("[GuardPipeline] Breaker OPEN for %s, skipping call", pid)
                results.append(
                    GuardResult(
                        provider_id=pid,
                        stage=guard_stage,
                        decision=Decision.ERROR,
                        error="circuit_breaker_open",
                    )
                )
                continue

            try:
                result = provider.scan_safely(
                    guard_stage, text, prompt=prompt, context=context
                )
                results.append(result)
                if breaker_eligible:
                    if result.decision == Decision.ERROR or result.error:
                        self.breaker.record_error(pid, result.error)
                    else:
                        self.breaker.record_success(pid)
            except Exception as exc:  # noqa: BLE001 — explicit fail-safe
                # scan_safely already catches most things, but double-guard.
                logger.exception("[GuardPipeline] Provider %s crashed", pid)
                if breaker_eligible:
                    self.breaker.record_error(pid, str(exc))
                results.append(
                    GuardResult(
                        provider_id=pid,
                        stage=guard_stage,
                        decision=Decision.ERROR,
                        error=str(exc)[:200],
                    )
                )

        # --- Evaluate ---------------------------------------------------
        try:
            outcome = self.policy_engine.evaluate(results)
        except Exception as exc:  # noqa: BLE001 — explicit fail-safe
            logger.exception("[GuardPipeline] PolicyEngine crashed")
            # Fail-safe: treat as LOG_ONLY so a policy bug never blocks
            # legitimate traffic.
            outcome = PolicyOutcome(
                decision=Decision.LOG_ONLY,
                had_error=True,
                results=list(results),
                reason=f"policy-engine crash: {exc}"[:400],
            )

        # --- Persist incident entry -------------------------------------
        if outcome.should_persist and self.incident_log is not None:
            try:
                categories_by_provider = {
                    r.provider_id: [c.value for c in r.categories]
                    for r in results
                }
                self.incident_log.log_event(
                    kind="guard_event",
                    stage=guard_stage.value,
                    decision=outcome.decision.value,
                    triggering_category=(
                        outcome.triggering_category.value
                        if outcome.triggering_category
                        else None
                    ),
                    triggering_providers=list(outcome.triggering_providers),
                    categories=categories_by_provider,
                    reason=outcome.reason,
                    had_error=outcome.had_error,
                    csam_flag=outcome.csam_flag,
                    user_message=outcome.user_message,
                    latency_ms=round(sum(r.latency_ms for r in results), 3),
                )
            except Exception:  # noqa: BLE001 — audit must NEVER crash the path
                logger.exception("[GuardPipeline] incident persist failed")

        # --- Return verdict ----------------------------------------------
        return GuardVerdict(
            blocked=outcome.decision in (Decision.HARD_BLOCK, Decision.SOFT_BLOCK),
            decision=outcome.decision,
            user_message=outcome.user_message,
            outcome=outcome,
        )


def make_tool_policy_hook(pipeline: GuardPipeline):
    """Build a ToolExecutor ``policy_hook`` backed by a GuardPipeline.

    The returned hook serialises the tool arguments (JSON, ``default=str``,
    capped at 8000 chars), runs them through the pipeline as a PRE_PROMPT
    scan, and returns a ``"<decision>: <message>"`` veto string when the
    pipeline blocks, else None. It never raises — a guard bug must never
    block work.
    """

    def hook(tool, arguments) -> Optional[str]:
        try:
            args_json = json.dumps(arguments or {}, ensure_ascii=False, default=str)
        except Exception:
            args_json = str(arguments)
        args_json = args_json[:8000]
        verdict = pipeline.run(
            GuardStage.PRE_PROMPT, f"tool:{tool.spec.name}\n{args_json}"
        )
        if verdict.blocked:
            return (
                f"{verdict.decision.value}: "
                f"{verdict.user_message or verdict.outcome.reason or 'blocked by policy'}"
            )
        return None

    return hook
