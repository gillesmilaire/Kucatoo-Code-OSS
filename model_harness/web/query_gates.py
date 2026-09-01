"""Query gates — trial/role gating, input validation (images, context files, mode), and stats settings (S4.3 split; moved verbatim from routes_query.py)."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any

from flask import Response, g, has_request_context, jsonify, request, stream_with_context

from model_harness.agents.modes import AgentMode, parse_mode
from model_harness.core.interfaces import HarnessError
from model_harness.skilldag import enrich_with_skilldag, schedule_mining
from model_harness.web import clients as clients_store
from model_harness.web import guests
from model_harness.web import subscriber_limits
from model_harness.web.permissions import (
    DEFAULT_TIMEOUT_SEC,
    live_agent_runs,
    permission_manager,
)
from model_harness.web.memory_proposals import extract_memory_proposal
from model_harness.web.runtime import stream
from model_harness.web.sessions import get_agent_message_store, get_session_store
from model_harness.web.routes_common import (
    _default_model_id,
    _error_response,
    _record_history,
    _record_trace,
    get_harness,
    self_workspace_active,
)
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import (
    SSE_HEADERS,
    json_dumps,
    jsonify_safe,
    sse_event,
)

logger = logging.getLogger(__name__)


#: Models a hosted trial user may run on the operator's shared key.
TRIAL_MODELS = ["deepseek-v4-flash"]

# Caps for /api/query image uploads: at most 4 images, at most 10 MB of
# base64 data-URL payload in total (measured on the encoded strings).
MAX_QUERY_IMAGES = 4
MAX_QUERY_IMAGE_BYTES = 10 * 1024 * 1024

# Caps for /api/query context files: at most 20 workspace-relative text
# files, 200 KB of raw content in total, 20 KB kept per file.
MAX_CONTEXT_FILES = 20
MAX_CONTEXT_TOTAL_BYTES = 200 * 1024
MAX_CONTEXT_FILE_CHARS = 20 * 1024


def _trial_user_id() -> str | None:
    """The Clerk user id when this request is a capped hosted trial user.

    Active only when TRIAL_LIMITS_ENABLED is truthy AND the request
    authenticated via a Clerk session JWT (not the KUCATOO_API_TOKEN path) AND the
    user has no active/trialing subscription row. None means uncapped.
    """
    if not clients_store.trial_limits_enabled():
        return None
    if getattr(g, "user_role", None) != "token":
        return None
    if getattr(g, "auth_via", None) != "clerk":
        return None
    clerk_user_id = getattr(g, "clerk_user_id", None)
    if not clerk_user_id:
        return None
    if clients_store.has_active_subscription(clerk_user_id):
        return None
    return clerk_user_id


def subscriber_gate_error(model_id: str | None) -> str | None:
    """The subscriber shared-model gate: a message to 402, or None.

    Applies to PAID subscribers (active subscription) driving the shared
    DeepSeek models: the model must be in the tier's shared set and the
    tier's dollar budget must not be exhausted. A user's OWN provider key
    always bypasses (BYOK runs on their quota). On the allowed shared-key
    path it sets ``g.subscriber_shared`` (cost recording at stream done)
    and ``g.subscriber_tier`` (status payloads).
    """
    if (getattr(g, "user_role", None) != "token"
            or getattr(g, "auth_via", None) != "clerk"):
        return None
    clerk_user_id = getattr(g, "clerk_user_id", None)
    if not clerk_user_id:
        return None
    row = clients_store.find_client(clerk_user_id)
    if row is None or not clients_store.has_active_subscription(clerk_user_id):
        return None  # trials/guests/unmanaged paths are handled elsewhere
    # NOTE: the bandwidth gate deliberately does NOT block chat/inference
    # here — it gates only tool execution (see the tool_gate_handler and
    # subscriber_limits.bandwidth_tool_gate), since egress is mostly text on
    # the chat path and tool downloads are what reach gigabytes.
    if model_id is None:
        model_id = _default_model_id(get_harness())
    cfg_model = get_harness().registry.get(model_id)
    own_key = bool(
        cfg_model is not None
        and clients_store.get_subscriber_key(clerk_user_id, cfg_model.provider))
    allowed, message = subscriber_limits.gate(
        model_id, clerk_user_id, own_key, row)
    if not allowed:
        return message
    if not own_key:
        g.subscriber_shared = True
        g.subscriber_tier = row.get("tier") or "basic"
    return None


# Plan mode output files: Plan-N.md in the workspace root, where N is
# one greater than the highest existing plan number (first file is
# Plan-0.md).
_PLAN_FILE_RE = re.compile(r"^Plan-(\d+)\.md$")


def _history_workspace() -> str:
    """Workspace tag for history entries: the active workspace's path
    relative to the workspaces root ("" when unknown). Fail-open — history
    recording must never break a query."""
    try:
        from model_harness.tools.ported import common as ported_common
        from model_harness.web.routes_workspaces import _workspace_rel
        return _workspace_rel(ported_common.get_workspace_root()) or ""
    except Exception:
        return ""


def _validate_context_files(context_files: Any) -> str | None:
    """Validate the ``context_files`` field (paths + traversal check).

    Returns an error message string, or None when acceptable.
    """
    if not isinstance(context_files, list) or not all(
        isinstance(p, str) for p in context_files
    ):
        return "context_files must be a list of workspace-relative paths."
    if len(context_files) > MAX_CONTEXT_FILES:
        return f"At most {MAX_CONTEXT_FILES} context files per query."
    from model_harness.tools.dtos import PathTraversalError
    from model_harness.tools.ported import common as ported_common
    for path in context_files:
        try:
            ported_common.resolve_path(path, "context_files")
        except PathTraversalError:
            return f"context file path escapes the workspace: {path}"
    return None


def _build_context_block(context_files: list[str]) -> str:
    """Read context files and build the ``=== Context files ===`` block.

    Binary/non-UTF-8 files and unreadable paths are skipped (validation
    already rejected traversal); each file is truncated and the total
    payload is capped. Fail-open: context files never break a query.
    """
    from model_harness.tools.ported import common as ported_common

    parts: list[str] = []
    total_bytes = 0
    for path in context_files:
        try:
            resolved = ported_common.resolve_path(path, "context_files")
            if not resolved.is_file():
                continue
            raw = resolved.read_bytes()
            if b"\x00" in raw[:8192]:
                continue  # binary file
            text = raw.decode("utf-8")
        except Exception:
            continue
        total_bytes += len(raw)
        if total_bytes > MAX_CONTEXT_TOTAL_BYTES:
            break
        if len(text) > MAX_CONTEXT_FILE_CHARS:
            text = (
                text[:MAX_CONTEXT_FILE_CHARS]
                + f"\n... (truncated, {len(text) - MAX_CONTEXT_FILE_CHARS} more chars)"
            )
        parts.append(f"{path}:\n{text}")
    if not parts:
        return ""
    return "=== Context files ===\n" + "\n\n".join(parts)


def _validate_query_inputs(
    model_cfg,
    resolved_model: str,
    images: Any,
    reasoning_effort: Any,
    thinking: Any = None,
    context_files: Any = None,
) -> str | None:
    """Validate images/reasoning_effort/thinking against the model.

    Returns:
        An error message string, or None when the inputs are acceptable.
    """
    if context_files is not None:
        context_error = _validate_context_files(context_files)
        if context_error is not None:
            return context_error
    if images is not None:
        if not isinstance(images, list) or not all(
            isinstance(i, str) for i in images
        ):
            return "images must be a list of base64 data-URL strings."
        if len(images) > MAX_QUERY_IMAGES:
            return f"At most {MAX_QUERY_IMAGES} images per query."
        total_bytes = sum(len(i.encode("utf-8")) for i in images)
        if total_bytes > MAX_QUERY_IMAGE_BYTES:
            return (
                f"Image payload too large: {total_bytes} bytes exceeds the "
                f"{MAX_QUERY_IMAGE_BYTES}-byte limit."
            )
        if images and model_cfg is not None and not model_cfg.supports_vision:
            return f"model '{resolved_model}' does not support image input"
    if reasoning_effort is not None:
        if model_cfg is not None and not getattr(
            model_cfg, "supports_reasoning_effort", False
        ):
            return f"model '{resolved_model}' does not support reasoning_effort"
        allowed = getattr(model_cfg, "reasoning_efforts", None) or []
        if allowed and reasoning_effort not in allowed:
            return (
                f"invalid reasoning_effort '{reasoning_effort}' for model "
                f"'{resolved_model}'. Allowed values: {allowed}"
            )
    if thinking is not None and model_cfg is not None and not getattr(
        model_cfg, "supports_thinking_toggle", False
    ):
        return f"model '{resolved_model}' does not support the thinking toggle"
    return None


# ── Query (SSE) — the core integration point ───────────────────────


def _stats_model_settings(harness, model_id, temperature, thinking):
    """Resolve (provider, effective temperature) for a stats record.

    Fail-open: a missing/unknown model yields (None, None). Effective
    temperature = per-call override, else the registry config temperature —
    or its ``temperature_thinking_disabled`` variant when thinking is
    explicitly off and that variant is set (the lock_temperature quirk).
    """
    cfg = None
    try:
        if model_id:
            cfg = harness.registry.get(model_id)
    except Exception:
        cfg = None
    provider = getattr(cfg, "provider", None)
    if temperature is not None:
        effective_temp = temperature
    elif cfg is not None:
        effective_temp = cfg.temperature
        disabled = getattr(cfg, "temperature_thinking_disabled", None)
        if thinking is False and disabled is not None:
            effective_temp = disabled
    else:
        effective_temp = None
    return provider, effective_temp


# ── Permissions (agent confirmation / question flow) ────────────────
