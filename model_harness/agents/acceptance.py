"""Independent, read-only acceptance review for a completed agent run.

The reviewer is a fresh ReAct agent driven through ``AgentFramework`` directly.
It never enters the web run pipeline, cannot ask for more authority, and must
judge the live workspace rather than the executor's account of its own work.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


_MAX_DEFICIENCIES = 25
_MAX_RUNTIME_TARGETS = 8
_MAX_URL_CHARS = 2048
_MAX_REVIEW_OUTPUT_CHARS = 100_000
_MAX_EVIDENCE_CHARS = 20_000
_MAX_PROMPT_CHARS = 24_000

_FIELD_LIMITS = {
    "priority": 32,
    "expected": 1_500,
    "observed": 1_500,
    "evidence": 4_000,
    "remediation_prompt": 2_000,
    "done_when": 1_500,
    "validation": 1_500,
}

# Deliberately an allowlist, not a check of a tool's self-declared read_only
# flag. In particular, read-only git tools, network/login tools, and question
# tools are outside the acceptance reviewer's authority too.
_READ_ONLY_TOOLS = frozenset({
    "read_file",
    "read_file_lines",
    "read_pdf",
    "list_files",
    "find_files",
    "file_tree",
    "file_exists",
    "grep_search",
    "find_definition",
    "find_references",
    "compare_file_content",
    "analyze_stacktrace",
    "detect_orphaned_code",
    "check_structure",
    "check_permissions",
    "detect_tech_stack",
    "detect_package_manager",
})
_VERIFIER_TOOLS = frozenset({
    "run_tests",
    "run_python_script",
    "run_python_code",
    "validate_python_syntax",
    "validate_code_quality",
    "validate_runtime",
})
_ALLOWED_TOOLS = _READ_ONLY_TOOLS | _VERIFIER_TOOLS
_REVIEW_STATUSES = {"passed", "deficient", "inconclusive", "error"}
_EVIDENCE_STATUSES = {"passed", "deficient", "inconclusive"}
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_RUNTIME_UI_RE = re.compile(
    r"(?i)\b(?:browser|css|dashboard|frontend|html|landing\s+page|"
    r"react|svelte|ui|user\s+interface|vue|web\s*app|web\s*page|"
    r"web\s*site|website)\b"
)

_REVIEWER_SYSTEM_PROMPT = """\
You are a fresh, independent acceptance reviewer. Be skeptical and precise.
Inspect the actual workspace, the live TODO document when supplied, and the
produced artifacts before deciding. The executor's trace and self-assessment
are not evidence and are not supplied to you.

AUTHORITY IS STRICTLY LIMITED to the allowed local read-only inspection tools
and explicit verifier tools. Never write, edit, delete, deploy, use a shell,
use git, invoke a subagent, or ask the user a question. Do not request more
authority. validate_runtime is permitted only with auto_fix explicitly false.
A denied tool or failed verification is evidence of a boundary, never a reason
to claim success.

When you have enough evidence, return only the requested JSON object. Use
"passed" only when concrete evidence supports every acceptance criterion.
Use "deficient" for concrete unmet requirements, with actionable findings.
Use "inconclusive" when the available evidence cannot support a decision.
If no runtime targets are supplied, runtime evidence is inconclusive; an
overall pass is still possible only when the goal clearly needs no runtime UI.
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: Any, limit: int, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, (list, tuple, set)):
        value = "; ".join(str(item) for item in value if item is not None)
    elif isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False, default=str)
    normalized = " ".join(str(value).split())
    return normalized[:limit] if normalized else default


def _dependencies(value: Any) -> list[str]:
    if value is None:
        return []
    raw = value if isinstance(value, (list, tuple)) else [value]
    result: list[str] = []
    for item in raw:
        dependency = _text(item, 64)
        if dependency and dependency not in result:
            result.append(dependency)
        if len(result) >= 12:
            break
    return result


def _normalize_deficiency(raw: Any, index: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each deficiency must be an object")
    expected = _text(raw.get("expected"), _FIELD_LIMITS["expected"])
    observed = _text(raw.get("observed"), _FIELD_LIMITS["observed"])
    if not expected or not observed:
        raise ValueError("each deficiency requires expected and observed")
    deficiency_id = f"D-{index:02d}"
    done_when = _text(
        raw.get("done_when"),
        _FIELD_LIMITS["done_when"],
        f"The expected outcome is satisfied: {expected}",
    )
    return {
        "id": deficiency_id,
        "priority": _text(
            raw.get("priority"), _FIELD_LIMITS["priority"], "medium"
        ).lower(),
        "expected": expected,
        "observed": observed,
        "evidence": _text(
            raw.get("evidence"), _FIELD_LIMITS["evidence"], observed
        ),
        "remediation_prompt": _text(
            raw.get("remediation_prompt"),
            _FIELD_LIMITS["remediation_prompt"],
            f"Resolve this acceptance deficiency: {expected}",
        ),
        "done_when": done_when,
        "depends_on": [
            item for item in _dependencies(raw.get("depends_on"))
            if item != deficiency_id
        ],
        "validation": _text(
            raw.get("validation"), _FIELD_LIMITS["validation"], done_when
        ),
    }


def _normalize_deficiencies(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("deficiencies must be a list")
    if len(raw) > _MAX_DEFICIENCIES:
        raw = raw[:_MAX_DEFICIENCIES]
    return [
        _normalize_deficiency(item, index)
        for index, item in enumerate(raw, start=1)
    ]


def _display_deficiencies(record: dict) -> list[dict]:
    """Normalize persisted display data without trusting client-only fields."""
    result: list[dict] = []
    raw_items = record.get("deficiencies")
    if not isinstance(raw_items, list):
        return result
    for index, raw in enumerate(raw_items[:_MAX_DEFICIENCIES], start=1):
        if not isinstance(raw, dict):
            continue
        candidate = dict(raw)
        candidate.setdefault("expected", "Not specified")
        candidate.setdefault("observed", "Not specified")
        try:
            item = _normalize_deficiency(candidate, index)
        except ValueError:
            continue
        item["id"] = _text(raw.get("id"), 64, item["id"])
        result.append(item)
    return result


def _base_record(
    *,
    harness: Any,
    parent_run_id: str,
    review_id: str | None,
) -> dict:
    config = getattr(harness, "config", None)
    model = (
        getattr(config, "acceptance_review_model_id", None)
        or getattr(config, "review_model_id", None)
        or getattr(config, "default_model", None)
    )
    return {
        "review_id": _text(review_id, 128)
        or f"acceptance_{uuid.uuid4().hex}",
        "parent_run_id": _text(parent_run_id, 256),
        "status": "inconclusive",
        "deficiencies": [],
        "report_markdown": "",
        "report_path": None,
        "model": _text(model, 256) or None,
        "created_at": _now_iso(),
        "error": None,
        "remediation": {
            "status": "not_offered",
            "todo_path": None,
            "created_at": None,
        },
        "runtime_evidence": {
            "status": "inconclusive",
            "targets": [],
            "evidence": None,
            "error": None,
        },
    }


def _finish_record(
    record: dict,
    status: str,
    deficiencies: list[dict] | None = None,
    error: str | None = None,
) -> dict:
    deficiencies = list(deficiencies or [])
    if status not in _REVIEW_STATUSES:
        status = "inconclusive"
        error = error or "Reviewer returned an invalid status"
    if status == "passed" and deficiencies:
        status = "inconclusive"
        error = error or "A passed review cannot contain deficiencies"
        deficiencies = []
    if status == "deficient" and not deficiencies:
        status = "inconclusive"
        error = error or "A deficient review requires at least one deficiency"
    if status == "error" and not error:
        error = "Reviewer reported an error"
    record["status"] = status
    record["deficiencies"] = deficiencies
    record["error"] = _text(error, 2_000) or None
    record["remediation"] = {
        "status": "pending" if status == "deficient" else "not_offered",
        "todo_path": None,
        "created_at": None,
    }
    record["report_markdown"] = render_acceptance_report(record)
    return record


def _todo_deficiencies(todo_path: str, leaves: list[Any]) -> list[dict]:
    deficiencies: list[dict] = []
    for item in leaves[:_MAX_DEFICIENCIES]:
        item_id = _text(getattr(item, "item_id", ""), 64, "unknown")
        task = _text(getattr(item, "text", ""), 1_000, "Unnamed TODO leaf")
        expected = f"TODO leaf {item_id} is complete: {task}"
        done_when = (
            f"TODO leaf {item_id} is checked and its stated verification passes"
        )
        raw = {
            "priority": "high",
            "expected": expected,
            "observed": f"Live TODO leaf {item_id} remains unchecked: {task}",
            "evidence": f"Live read of {todo_path}, item {item_id}: unchecked",
            "remediation_prompt": (
                f"Execute TODO leaf {item_id}: {task}. Complete its focused "
                "verification before checking it off."
            ),
            "done_when": done_when,
            "depends_on": [],
            "validation": (
                f"Re-read {todo_path}, confirm leaf {item_id} is checked, "
                "and inspect its verification evidence"
            ),
        }
        deficiencies.append(_normalize_deficiency(raw, len(deficiencies) + 1))
    return deficiencies


def _json_safe(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return _text(value, _MAX_EVIDENCE_CHARS)


def _bounded_evidence(value: Any) -> Any:
    safe = _json_safe(value)
    serialized = json.dumps(safe, ensure_ascii=False, default=str)
    if len(serialized) <= _MAX_EVIDENCE_CHARS:
        return safe
    return {
        "truncated": True,
        "text": serialized[:_MAX_EVIDENCE_CHARS],
    }


def _normalize_targets(targets: list[dict]) -> list[dict]:
    if not isinstance(targets, list):
        raise ValueError("runtime_targets must be a list")
    normalized: list[dict] = []
    for raw in targets[:_MAX_RUNTIME_TARGETS]:
        if not isinstance(raw, dict):
            raise ValueError("each runtime target must be an object")
        url = _text(raw.get("url"), _MAX_URL_CHARS)
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("each runtime target requires an http(s) URL")
        item: dict[str, Any] = {}
        for key, value in list(raw.items())[:16]:
            name = _text(key, 64)
            if name:
                item[name] = _bounded_evidence(value)
        item["url"] = url
        item["role"] = _text(raw.get("role"), 64, "anonymous")
        normalized.append(item)
    return normalized


def _collected_status(raw: Any) -> str:
    if isinstance(raw, dict):
        status = str(raw.get("status", "")).strip().lower()
        if status in _EVIDENCE_STATUSES:
            return status
        if status == "error":
            return "inconclusive"
        for key in ("passed", "ok", "success"):
            if isinstance(raw.get(key), bool):
                return "passed" if raw[key] else "inconclusive"
        if raw.get("errors") or raw.get("error"):
            return "inconclusive"
        return "passed"
    if isinstance(raw, list):
        if not raw:
            return "inconclusive"
        if any(isinstance(item, dict) and item.get("error") for item in raw):
            return "inconclusive"
        return "passed"
    return "passed" if raw else "inconclusive"


async def _collect_runtime_evidence(targets: list[dict] | None) -> dict:
    if not targets:
        return {
            "status": "inconclusive",
            "targets": [],
            "evidence": None,
            "error": None,
            "summary": "No runtime targets supplied",
        }
    try:
        normalized = _normalize_targets(targets)
        if not normalized:
            raise ValueError("no usable runtime targets")
    except Exception as exc:
        return {
            "status": "inconclusive",
            "targets": [],
            "evidence": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    try:
        from model_harness.web.acceptance_browser import collect_browser_evidence

        raw = await asyncio.to_thread(collect_browser_evidence, normalized)
        status = _collected_status(raw)
        error = None
        if isinstance(raw, dict) and raw.get("error"):
            error = _text(raw.get("error"), 2_000) or None
        return {
            "status": status,
            "targets": normalized,
            "evidence": _bounded_evidence(raw),
            "error": error,
            "collector_status": status,
        }
    except Exception as exc:
        return {
            "status": "inconclusive",
            "targets": normalized,
            "evidence": None,
            "error": f"{type(exc).__name__}: {exc}",
            "collector_status": "inconclusive",
        }


def _apply_runtime_assessment(record: dict, parsed: dict, has_targets: bool) -> None:
    evidence = record["runtime_evidence"]
    collector_status = evidence.get("collector_status", evidence["status"])
    assessment = parsed.get("runtime_evidence")
    summary = None
    status = None
    if isinstance(assessment, dict):
        status = str(assessment.get("status", "")).strip().lower()
        summary = assessment.get("summary")
    elif isinstance(assessment, str):
        status = assessment.strip().lower()
    if status not in _EVIDENCE_STATUSES:
        status = None
    # Collection failures cannot be talked away by the model. Otherwise the
    # reviewer assesses the collected browser observations, not just their exit.
    if not has_targets or evidence.get("error") and not evidence.get("evidence"):
        evidence["status"] = "inconclusive"
    elif status:
        if status == "passed" and collector_status != "passed":
            evidence["status"] = collector_status
        else:
            evidence["status"] = status
    if summary is not None:
        evidence["summary"] = _text(summary, 2_000)
    if not has_targets:
        evidence["status"] = "inconclusive"


def _extract_json_object(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("reviewer returned no JSON object")
    text = raw.strip()
    if len(text) > _MAX_REVIEW_OUTPUT_CHARS:
        raise ValueError("reviewer output exceeded the parse bound")
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _end = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("reviewer output did not contain valid JSON")


def _result_output(result: Any) -> Any:
    if isinstance(result, dict):
        if "output" in result:
            return result["output"]
        if "status" in result and "deficiencies" in result:
            return result
        return None
    output = getattr(result, "output", None)
    if output is not None:
        return output
    if isinstance(result, str):
        return result
    return None


def _result_errors(result: Any) -> list[str]:
    errors: list[str] = []
    for step in getattr(result, "steps", []) or []:
        error = _text(getattr(step, "error", None), 500)
        if error:
            errors.append(error)
    return errors[-3:]


def _result_failed(result: Any) -> bool:
    status = getattr(result, "status", None)
    value = getattr(status, "value", status)
    return str(value or "").strip().lower() == "failed"


def _build_prompt(
    *,
    goal: str,
    workspace_root: str,
    todo_path: str | None,
    todo_markdown: str,
    runtime_evidence: dict,
) -> str:
    runtime_json = json.dumps(
        runtime_evidence, ensure_ascii=False, default=str
    )[:8_000]
    prompt = f"""\
Review this completed work independently. Inspect the workspace and artifacts
with tools before returning a verdict. Do not rely on an executor trace.

GOAL (bounded):
{str(goal or "").strip()[:6_000]}

WORKSPACE ROOT:
{workspace_root}

LIVE TODO PATH:
{todo_path or "none"}

LIVE TODO DOCUMENT (already read; unchecked leaves were handled before you):
{todo_markdown[:6_000] or "none"}

RUNTIME EVIDENCE (read-only collection; bounded):
{runtime_json}

Return ONLY one JSON object with this shape:
{{
  "status": "passed" | "deficient" | "inconclusive",
  "deficiencies": [
    {{
      "priority": "critical" | "high" | "medium" | "low",
      "expected": "required outcome",
      "observed": "actual outcome",
      "evidence": "file:line, TODO item, verifier, or browser observation",
      "remediation_prompt": "one concrete executable repair",
      "done_when": "objective completion condition",
      "depends_on": ["D-01"],
      "validation": "focused verification command or inspection"
    }}
  ],
  "runtime_required": true | false,
  "runtime_evidence": {{"status": "passed" | "deficient" | "inconclusive",
                         "summary": "evidence boundary"}}
}}
A passed status requires an empty deficiencies list. A deficient status
requires at least one complete deficiency. Never invent evidence.
"""
    return prompt[:_MAX_PROMPT_CHARS]


def _install_reviewer_gates(agent: Any) -> None:
    async def tool_gate(tool_name: str, arguments: dict | None = None):
        name = str(tool_name)
        if name not in _ALLOWED_TOOLS:
            return False, (
                f"Acceptance review denied '{name}': only local read-only "
                "inspection and explicit verifier tools are allowed"
            )
        if name == "validate_runtime" and arguments is not None:
            if arguments.get("auto_fix") is not False:
                return False, "validate_runtime requires auto_fix=False"
        return True, ""

    async def internal_confirmation(tool_name: str, arguments: dict) -> bool:
        name = str(tool_name)
        if name not in _VERIFIER_TOOLS:
            return False
        if name == "validate_runtime":
            return arguments.get("auto_fix") is False
        return True

    agent.tool_gate_handler = tool_gate
    agent.confirmation_handler = internal_confirmation
    agent.question_handler = None
    agent.checkpoint_handler = None
    agent.mode_escalation_handler = None
    agent.step_gate_handler = None


async def run_acceptance_review(
    harness: Any,
    *,
    goal: str,
    todo_path: str | None,
    workspace_root: str,
    runtime_targets: list[dict] | None = None,
    parent_run_id: str,
    review_id: str | None = None,
) -> dict:
    """Run an independent acceptance review and return a persistable record."""
    record = _base_record(
        harness=harness, parent_run_id=parent_run_id, review_id=review_id
    )

    todo_markdown = ""
    if todo_path:
        try:
            from model_harness.agents.todo_doc import TodoDocument

            document = TodoDocument.load(todo_path)
            todo_markdown = document.to_markdown()
            unchecked = [item for item in document.leaves if not item.checked]
            if unchecked:
                deficiencies = _todo_deficiencies(todo_path, unchecked)
                return _finish_record(record, "deficient", deficiencies)
            if not document.all_complete:
                return _finish_record(
                    record,
                    "inconclusive",
                    error="TODO document has no executable leaves",
                )
        except Exception as exc:
            return _finish_record(
                record,
                "error",
                error=f"TODO inspection failed: {type(exc).__name__}: {exc}",
            )

    try:
        root = Path(workspace_root).resolve()
        if not root.is_dir():
            raise ValueError("workspace_root is not a directory")
    except Exception as exc:
        return _finish_record(
            record,
            "error",
            error=f"Workspace inspection failed: {type(exc).__name__}: {exc}",
        )

    has_targets = bool(runtime_targets)
    record["runtime_evidence"] = await _collect_runtime_evidence(runtime_targets)
    prompt = _build_prompt(
        goal=goal,
        workspace_root=str(root),
        todo_path=todo_path,
        todo_markdown=todo_markdown,
        runtime_evidence=record["runtime_evidence"],
    )

    from model_harness.tools.ported import common

    # A ContextVar token restores a caller's guest/workspace scope exactly;
    # ToolExecutor copies this context into synchronous tool threads.
    scope_token = common._SCOPED_ROOT.set(root)
    try:
        framework = getattr(harness, "agent_framework", None)
        if framework is None:
            from model_harness.agents.framework import AgentFramework

            framework = AgentFramework(
                harness=harness,
                tool_system=getattr(harness, "tool_system", None),
            )
        agent = framework.create_agent(
            agent_type="react",
            model_id=record["model"],
            max_steps=12,
            max_retries=1,
            auto_confirm_tools=False,
            mode="write_test",
            system_prompt=_REVIEWER_SYSTEM_PROMPT,
            memory_recall_enabled=False,
            memory_write_enabled=False,
            skills_catalog_enabled=False,
            domain_context_enabled=False,
            compaction_enabled=False,
        )
        _install_reviewer_gates(agent)
        result = await framework.run_agent(agent, prompt)
    except Exception as exc:
        return _finish_record(
            record,
            "error",
            error=f"Reviewer run failed: {type(exc).__name__}: {exc}",
        )
    finally:
        common._SCOPED_ROOT.reset(scope_token)

    actual_model = getattr(result, "model_used", None) or getattr(
        agent, "serving_model", None
    )
    if actual_model:
        record["model"] = _text(actual_model, 256) or record["model"]
    if _result_failed(result):
        return _finish_record(
            record,
            "error",
            error="Reviewer agent ended in a failed state",
        )

    try:
        parsed = _extract_json_object(_result_output(result))
        status = str(parsed.get("status", "")).strip().lower()
        if status not in _REVIEW_STATUSES:
            raise ValueError(f"invalid reviewer status: {status!r}")
        deficiencies = _normalize_deficiencies(parsed.get("deficiencies", []))
        if status == "passed" and deficiencies:
            raise ValueError("a passed review cannot contain deficiencies")
        if status == "deficient" and not deficiencies:
            raise ValueError("a deficient review requires a deficiency")
    except Exception as exc:
        return _finish_record(
            record,
            "inconclusive",
            error=f"Reviewer output invalid: {type(exc).__name__}: {exc}",
        )

    _apply_runtime_assessment(record, parsed, has_targets)
    tool_errors = _result_errors(result)
    if status == "passed" and tool_errors:
        status = "inconclusive"
        deficiencies = []
        record["error"] = "Reviewer tool errors: " + "; ".join(tool_errors)
    if (
        status == "passed"
        and has_targets
        and record["runtime_evidence"]["status"] != "passed"
    ):
        status = "inconclusive"
        record["error"] = "Runtime evidence does not support a pass"
    if (
        status == "passed"
        and not has_targets
        and (
            parsed.get("runtime_required") is True
            or _RUNTIME_UI_RE.search(str(goal or ""))
        )
    ):
        status = "inconclusive"
        record["error"] = "Runtime UI evidence was required but not supplied"
    return _finish_record(
        record, status, deficiencies, error=record.get("error")
    )


def render_acceptance_report(record: dict) -> str:
    """Render the persisted review record as a human-readable Markdown report."""
    status = _text(record.get("status"), 32, "inconclusive")
    lines = [
        "# Acceptance Review",
        "",
        f"- **Review ID:** {_text(record.get('review_id'), 128, 'unknown')}",
        f"- **Parent run:** {_text(record.get('parent_run_id'), 256, 'unknown')}",
        f"- **Status:** {status}",
        f"- **Model:** {_text(record.get('model'), 256, 'unknown')}",
        f"- **Created at:** {_text(record.get('created_at'), 64, 'unknown')}",
        f"- **Runtime evidence:** "
        f"{_text((record.get('runtime_evidence') or {}).get('status'), 32, 'inconclusive')}",
        "",
    ]
    if record.get("error"):
        lines.extend([
            f"**Error:** {_text(record.get('error'), 2_000)}",
            "",
        ])
    deficiencies = _display_deficiencies(record)
    if not deficiencies:
        lines.extend(["No deficiencies recorded.", ""])
        return "\n".join(lines).rstrip() + "\n"
    for item in deficiencies:
        dependencies = ", ".join(item["depends_on"]) or "None"
        lines.extend([
            f"## {item['id']} — {item['priority']}",
            "",
            f"- **Expected:** {item['expected']}",
            f"- **Observed:** {item['observed']}",
            f"- **Evidence:** {item['evidence']}",
            f"- **Remediation prompt:** {item['remediation_prompt']}",
            f"- **Done when:** {item['done_when']}",
            f"- **Dependencies:** {dependencies}",
            f"- **Validation:** {item['validation']}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def render_remediation_todo(record: dict) -> str:
    """Render unchecked executable leaves solely from persisted deficiencies."""
    review_id = _text(record.get("review_id"), 128, "unknown")
    lines = [
        f"# Remediation TODO — {review_id}",
        "",
        "Generated from the persisted acceptance review; complete each leaf's "
        "validation before checking it off.",
        "",
    ]
    deficiencies = _display_deficiencies(record)
    if not deficiencies:
        lines.extend(["No remediation tasks.", ""])
        return "\n".join(lines).rstrip() + "\n"
    for item in deficiencies:
        dependencies = ", ".join(item["depends_on"]) or "None"
        lines.extend([
            f"- [ ] {item['id']}: {item['remediation_prompt']}",
            f"  - **Priority:** {item['priority']}",
            f"  - **Expected:** {item['expected']}",
            f"  - **Observed:** {item['observed']}",
            f"  - **Evidence:** {item['evidence']}",
            f"  - **Done when:** {item['done_when']}",
            f"  - **Dependencies:** {dependencies}",
            f"  - **Validation:** {item['validation']}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def extract_loopback_targets(text: str) -> list[dict]:
    """Extract deduplicated, bounded anonymous targets for loopback URLs only."""
    targets: list[dict] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(str(text or "")[:1_000_000]):
        candidate = match.group(0).rstrip(".,;!?)}")
        if len(candidate) > _MAX_URL_CHARS:
            continue
        try:
            parsed = urlsplit(candidate)
            if parsed.scheme.lower() not in {"http", "https"}:
                continue
            hostname = parsed.hostname
            if not hostname or parsed.username or parsed.password:
                continue
            # Accessing port validates malformed/out-of-range port input.
            _ = parsed.port
            is_loopback = hostname.lower() == "localhost" or hostname.lower().endswith(
                ".localhost"
            )
            if not is_loopback:
                try:
                    is_loopback = ipaddress.ip_address(hostname).is_loopback
                except ValueError:
                    is_loopback = False
            if not is_loopback:
                continue
            url = urlunsplit((
                parsed.scheme.lower(),
                parsed.netloc,
                parsed.path,
                parsed.query,
                "",
            ))
        except (TypeError, ValueError):
            continue
        if url in seen:
            continue
        seen.add(url)
        targets.append({"url": url, "role": "anonymous"})
        if len(targets) >= _MAX_RUNTIME_TARGETS:
            break
    return targets
