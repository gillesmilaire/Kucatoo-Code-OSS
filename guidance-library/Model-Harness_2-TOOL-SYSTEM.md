# Model Harness — Phase 2: Tool System & Function Calling
 
    # Set resource limits BEFORE exec (Unix only; Windows fallback: timeout only)
    try:
        resource_mod.setrlimit(resource_mod.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))  # 256MB memory
        resource_mod.setrlimit(resource_mod.RLIMIT_CPU, (10, 10))  # 10s CPU time
    except (ValueError, AttributeError):
        pass  # Windows or unsupported — timeout still applies


import resource
import resource as resource_mod
> **PRD Series**: Model-Harness  
    import resource as resource_mod
> **Phase**: 2 — Tool System & Function Calling  
> **Target Models**: `glm-5.2-code`, `kimi-k2.7-code`, `kimi-k2.7-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`  
> **Status**: Draft v1.0  
> **Estimated Effort**: 3 sprints (6 weeks)  
> **Depends on**: Phase 0 (Foundation)

---

## 1. Executive Summary

### 1.1 Problem Statement

Models can declare intent to call tools, but the harness lacks:

- **Tool registry**: Central catalog of available tools with schemas
- **Schema generation**: Automatic JSON Schema from Python function signatures
- **Execution sandbox**: Secure, isolated tool execution
- **Result injection**: Properly injecting tool results back into the conversation
- **Parallel tool calls**: Handling multiple tool calls in a single turn
- **Tool versioning**: Managing breaking vs. non-breaking tool changes

### 1.2 Vision

A **Tool System** that lets any Python function be exposed to any model as a callable tool, with automatic schema generation, secure execution, and result management.

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Schema generation accuracy | 100% valid JSON Schema | Automated validation |
| Tool execution success rate | > 99% | Integration tests |
| Injection correctness | 100% | Model sees correct tool results |
| Security: no sandbox escapes | 0 incidents | Penetration testing |

---

## 2. Architecture

```
┌──────────────────────────────────────────────────┐
│              ModelHarness (Phase 0)                │
│  query(tools=[...]) →                              │
├──────────────────────────────────────────────────┤
│          Phase 2: Tool System                      │
│  ┌──────────────────────────────────────────────┐ │
│  │            ToolRegistry                       │ │
│  │  ┌─────────┐ ┌──────────┐ ┌──────────────┐  │ │
│  │  │ Schema  │ │ Tool     │ │ Tool         │  │ │
│  │  │ Generator│ │ Executor │ │ Versioning   │  │ │
│  │  └─────────┘ └──────────┘ └──────────────┘  │ │
│  └──────────────────────────────────────────────┘ │
│  ┌──────────────────────────────────────────────┐ │
│  │         Tool Execution Sandbox                │ │
│  │  ┌─────────┐ ┌──────────┐ ┌──────────────┐  │ │
│  │  │ Timeout │ │ Resource │ │ Output       │  │ │
│  │  │ Guard   │ │ Limit    │ │ Validator    │  │ │
│  │  └─────────┘ └──────────┘ └──────────────┘  │ │
│  └──────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────┘
```

---

## 3. Detailed Design

### 3.1 Tool Registry

#### 3.1.1 Tool Definition

```python
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
import inspect
from datetime import datetime
from typing import Any, Callable, Optional, Union
@dataclass
class ToolSpec:
    """Schema definition for a tool, following OpenAI tool format."""
    name: str
    description: str
    parameters: dict  # JSON Schema object
    required: list[str] = field(default_factory=list)

    def to_openai_tool(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": self.required,
                },
            },
        }

@dataclass
class Tool:
    """Registered tool with metadata and implementation."""
    spec: ToolSpec
    fn: Callable
    version: str = "1.0.0"
    tags: list[str] = field(default_factory=list)
    author: str = "system"
    created_at: datetime = field(default_factory=datetime.now)
    timeout_sec: float = 30.0
    rate_limit_rpm: int = 60
    requires_confirmation: bool = False
    is_async: bool = False
```

#### 3.1.2 Tool Registry

```python
class ToolRegistry:
    """Central registry for all available tools."""

    def __init__(self):
        self._tools: dict[str, Tool] = {}
        self._categories: dict[str, list[str]] = defaultdict(list)

    def register(
        self,
        fn: Callable = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        version: str = "1.0.0",
        tags: Optional[list[str]] = None,
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ):
        """Register a function as a tool. Can be used as decorator."""
        def _register(func: Callable) -> Tool:
            tool_name = name or func.__name__
            tool_desc = description or func.__doc__ or f"Execute {tool_name}"
            schema = self._generate_schema(func, tool_name, tool_desc)

            tool = Tool(
                spec=schema,
                fn=func,
                version=version,
                tags=tags or [],
                timeout_sec=timeout_sec,
                requires_confirmation=requires_confirmation,
                is_async=inspect.iscoroutinefunction(func),
            )
            self._tools[tool_name] = tool
            for tag in (tags or []):
                self._categories[tag].append(tool_name)
            return tool

        if fn is not None:
            return _register(fn)
        return _register

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def list_tools(self, tags: Optional[list[str]] = None) -> list[ToolSpec]:
        if not tags:
            return [t.spec for t in self._tools.values()]
        result = []
        for tag in tags:
            for name in self._categories.get(tag, []):
                tool = self._tools.get(name)
                if tool and tool.spec not in result:
                    result.append(tool.spec)
        return result

    def openai_tools(self, tags: Optional[list[str]] = None) -> list[dict]:
        return [s.to_openai_tool() for s in self.list_tools(tags)]

    def _generate_schema(
        self, func: Callable, name: str, description: str
    ) -> ToolSpec:
        """Auto-generate JSON Schema from function signature and docstrings."""
        sig = inspect.signature(func)
        params = {}
        required = []

        for param_name, param in sig.parameters.items():
            param_schema = self._type_to_schema(param.annotation, param_name)
            params[param_name] = param_schema

            # Check if parameter has a default
            if param.default is inspect.Parameter.empty:
                required.append(param_name)
            else:
                # Add default to schema
                params[param_name]["default"] = (
                    param.default if not isinstance(param.default, type) else None
                )

        return ToolSpec(
            name=name,
            description=description,
            parameters=params,
            required=required,
        )

    def _type_to_schema(self, annotation: type, name: str) -> dict:
        """Map Python types to JSON Schema types."""
        type_map = {
            str: {"type": "string"},
            int: {"type": "integer"},
            float: {"type": "number"},
            bool: {"type": "boolean"},
            list: {"type": "array", "items": {"type": "string"}},
            dict: {"type": "object"},
            type(None): {"type": "null"},
        }

        # Handle Optional[X] → oneOf [X, null]
        origin = getattr(annotation, "__origin__", None)
        if origin is Union:
            args = annotation.__args__
            non_none = [a for a in args if a is not type(None)]
            if len(non_none) == 1:
                base = self._type_to_schema(non_none[0], name)
                base["nullable"] = True
                return base

            # Union of multiple types
            return {
                "oneOf": [self._type_to_schema(a, name) for a in args if a is not type(None)]
            }

        # Handle List[X], Dict[str, X]
        if origin is list:
            item_type = getattr(annotation, "__args__", [str])[0]
            return {
                "type": "array",
                "items": self._type_to_schema(item_type, name),
            }

        if origin is dict:
            value_type = getattr(annotation, "__args__", [str, str])[1]
            return {
                "type": "object",
                "additionalProperties": self._type_to_schema(value_type, name),
            }

        return type_map.get(annotation, {"type": "string"})
```

### 3.2 Tool Execution Engine

#### 3.2.1 Sandboxed Execution

```python
import asyncio
import signal
from concurrent.futures import ThreadPoolExecutor, TimeoutError

class ToolExecutionError(Exception):
    """Raised when tool execution fails."""
    def __init__(self, tool_name: str, message: str, original_error: Optional[Exception] = None):
        self.tool_name = tool_name
        self.original_error = original_error
        super().__init__(f"Tool '{tool_name}' failed: {message}")

class ToolExecutor:
    """Executes tools with sandboxing, timeouts, and resource limits."""

    def __init__(self, max_workers: int = 4, max_memory_mb: int = 512):
        self._thread_pool = ThreadPoolExecutor(max_workers=max_workers)
        self._max_memory_mb = max_memory_mb

    async def execute(
        self, tool: Tool, arguments: dict, context: Optional[dict] = None
    ) -> dict:
        """Execute a tool with the given arguments."""
        result = {
            "tool_name": tool.spec.name,
            "success": False,
            "output": None,
            "error": None,
            "duration_ms": 0,
        }

        start = asyncio.get_event_loop().time()

        try:
            # Validate arguments against schema
            self._validate_arguments(tool.spec, arguments)

            # Execute with timeout
            if tool.is_async:
                output = await asyncio.wait_for(
                    tool.fn(**arguments),
                    timeout=tool.timeout_sec,
                )
            else:
                output = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(
                        self._thread_pool, tool.fn, **arguments
                    ),
                    timeout=tool.timeout_sec,
                )

            # Validate output
            output = self._serialize_output(output)
            result["success"] = True
            result["output"] = output

        except TimeoutError:
            result["error"] = f"Tool execution timed out after {tool.timeout_sec}s"
        except ToolExecutionError as e:
            result["error"] = str(e)
        except Exception as e:
            result["error"] = str(e)
        finally:
            result["duration_ms"] = int(
                (asyncio.get_event_loop().time() - start) * 1000
            )

        return result

    def _validate_arguments(self, spec: ToolSpec, args: dict):
        """Validate arguments against the tool's JSON Schema."""
        # Check required args
        for req in spec.required:
            if req not in args:
                raise ToolExecutionError(
                    spec.name,
                    f"Missing required argument: '{req}'"
                )

        # Type checking
        for key, value in args.items():
            prop_schema = spec.parameters.get(key, {})
            expected_type = prop_schema.get("type", "string")
            if not self._type_check(value, expected_type):
                raise ToolExecutionError(
                    spec.name,
                    f"Argument '{key}' expected type '{expected_type}', got {type(value).__name__}"
                )

    def _type_check(self, value: Any, expected_type: str) -> bool:
        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": (list, tuple),
            "object": dict,
            "null": type(None),
        }
        py_type = type_map.get(expected_type)
        if py_type is None:
            return True  # Unknown type, skip check
        return isinstance(value, py_type)

    def _serialize_output(self, output: Any) -> Any:
        """Convert output to JSON-serializable format."""
        if output is None:
            return None
        if isinstance(output, (str, int, float, bool)):
            return output
        if isinstance(output, (list, tuple)):
            return [self._serialize_output(item) for item in output]
        if isinstance(output, dict):
            return {str(k): self._serialize_output(v) for k, v in output.items()}
        return str(output)
```

#### 3.2.2 Tool Call Handler (Conversation Injection)

```python
class ToolCallHandler:
    """Handles the full tool call lifecycle: parse → execute → inject results."""

    def __init__(self, registry: ToolRegistry, executor: ToolExecutor):
        self.registry = registry
        self.executor = executor

    async def handle_tool_calls(
        self,
        model_response: ModelResponse,
        conversation: list[dict],
    ) -> list[dict]:
        """Process all tool calls from a model response and inject results."""
        if not model_response.tool_calls:
            return conversation

        # Add assistant message with tool calls
        assistant_msg = {
            "role": "assistant",
            "content": model_response.content or "",
            "tool_calls": [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["function"]["name"],
                        "arguments": tc["function"]["arguments"],
                    },
                }
                for tc in model_response.tool_calls
            ],
        }
        conversation.append(assistant_msg)

        # Execute each tool call
        for tc in model_response.tool_calls:
            name = tc["function"]["name"]
            raw_args = tc["function"]["arguments"]

            # Parse arguments (JSON string)
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError as e:
                arguments = {}
                error_msg = f"Failed to parse arguments JSON: {e}"

            # Lookup tool
            tool = self.registry.get(name)
            if not tool:
                result = {
                    "tool_name": name,
                    "success": False,
                    "error": f"Unknown tool: '{name}'",
                }
            else:
                result = await self.executor.execute(tool, arguments)

            # Inject tool result message
            tool_msg = {
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": json.dumps(result, ensure_ascii=False),
            }
            conversation.append(tool_msg)

        return conversation
```

### 3.3 Built-in System Tools

```python
# === File System Tools ===

@tool_registry.register(
    name="read_file",
    description="Read the contents of a file from the workspace",
    tags=["filesystem", "core"],
    requires_confirmation=False,
)
def read_file(filepath: str, max_lines: Optional[int] = None) -> str:
    """Read a file. If max_lines is set, return only the first N lines."""
    path = Path(filepath).resolve()
    if not path.exists():
        return f"Error: File '{filepath}' not found"
    if not path.is_file():
        return f"Error: '{filepath}' is not a file"

    content = path.read_text(encoding="utf-8")
    if max_lines:
        lines = content.splitlines()
        content = "\n".join(lines[:max_lines])
        if len(lines) > max_lines:
            content += f"\n... ({len(lines) - max_lines} more lines)"
    return content


@tool_registry.register(
    name="write_file",
    description="Write content to a file in the workspace",
    tags=["filesystem", "core"],
    requires_confirmation=True,
)
def write_file(filepath: str, content: str) -> str:
    """Write content to a file. Creates directories if needed."""
    path = Path(filepath).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Written {len(content)} bytes to '{filepath}'"


@tool_registry.register(
    name="list_files",
    description="List files in a directory matching a pattern",
    tags=["filesystem", "core"],
)
def list_files(directory: str = ".", pattern: str = "*", recursive: bool = False) -> str:
    """List files matching a glob pattern in a directory."""
    path = Path(directory).resolve()
    if not path.exists():
        return f"Error: Directory '{directory}' not found"

    if recursive:
        files = list(path.rglob(pattern))
    else:
        files = list(path.glob(pattern))

    result = []
    for f in sorted(files):
        rel = f.relative_to(Path.cwd())
        size = f.stat().st_size if f.is_file() else 0
        result.append(f"{'📄' if f.is_file() else '📁'} {rel} ({size:,} bytes)")

    return "\n".join(result) if result else "No files found."


# === Search & Knowledge Tools ===

@tool_registry.register(
    name="web_search",
    description="Search the web for current information",
    tags=["search", "knowledge"],
    timeout_sec=15.0,
)
def web_search(query: str, top_k: int = 5) -> str:
    """Perform a web search and return results."""
    import requests
    # Implementation depends on search provider
    # This is a stub — real implementation in Phase 7
    return f"Search results for '{query}' (top {top_k}):\n[Implementation pending Phase 7]"


@tool_registry.register(
    name="execute_python",
    description="Execute Python code in a sandboxed environment",
    tags=["code", "sandbox"],
    timeout_sec=30.0,
    requires_confirmation=True,
)
def execute_python(code: str, timeout_sec: int = 15) -> str:
    """Execute Python code in a restricted sandbox and return stdout."""
    import sys
    from io import StringIO
    import contextlib

    # SAFETY: Restricted builtins — NO file/network access
    safe_builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool,
        "chr": chr, "dict": dict, "divmod": divmod,
        "enumerate": enumerate, "filter": filter, "float": float,
        "format": format, "frozenset": frozenset, "hash": hash,
        "hex": hex, "id": id, "int": int, "isinstance": isinstance,
        "issubclass": issubclass, "iter": iter, "len": len,
        "list": list, "map": map, "max": max, "min": min,
        "next": next, "object": object, "oct": oct, "ord": ord,
        "pow": pow, "print": print, "range": range, "repr": repr,
        "reversed": reversed, "round": round, "set": set,
        "slice": slice, "sorted": sorted, "str": str, "sum": sum,
        "tuple": tuple, "type": type, "zip": zip,
        "True": True, "False": False, "None": None,
    }

    # Restricted globals — no imports beyond safe math
    safe_globals = {
        "__builtins__": safe_builtins,
        "__name__": "__sandbox__",
    }

    stdout = StringIO()
    try:
        with contextlib.redirect_stdout(stdout):
            compiled = compile(code, "<sandbox>", "exec")
            exec(compiled, safe_globals)
        return stdout.getvalue() or "Code executed successfully (no output)."
    except Exception as e:
        return f"Error: {type(e).__name__}: {e}"
```

---

## 4. Tool Lifecycle

### 4.1 State Machine

```
REGISTERED → VALIDATED → ACTIVE → DEPRECATED → REMOVED
                ↓
           FAILED (schema mismatch)
```

### 4.2 Versioning Strategy

| Version Change | Example | Impact |
|---------------|---------|--------|
| Patch | 1.0.0 → 1.0.1 | Backward-compatible (bug fix, new optional param) |
| Minor | 1.0.0 → 1.1.0 | Non-breaking addition (new optional tool) |
| Major | 1.0.0 → 2.0.0 | Breaking change (required param added, behavior change) |

```python
class ToolVersionManager:
    """Manage tool version compatibility."""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry
        self._migrations: dict[str, dict[str, Callable]] = {}  # tool → {from_ver → migration_fn}

    def register_migration(
        self, tool_name: str, from_version: str, migration_fn: Callable
    ):
        """Register a migration function for a tool version bump."""
        if tool_name not in self._migrations:
            self._migrations[tool_name] = {}
        self._migrations[tool_name][from_version] = migration_fn

    def migrate_arguments(
        self, tool_name: str, from_version: str, arguments: dict
    ) -> dict:
        """Migrate arguments from an older version to current."""
        migrations = self._migrations.get(tool_name, {})
        if from_version in migrations:
            return migrations[from_version](arguments)
        return arguments
```

---

## 5. Implementation Plan

### Sprint 1: Tool Registry & Schema Gen (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `ToolSpec` + `Tool` dataclasses | Dev | 3 | Data model |
| `ToolRegistry` with decorator API | Dev | 6 | Registration system |
| Schema generator (type → JSON Schema) | Dev | 8 | Auto-schema from signatures |
| Support for Optional, List, Dict types | Dev | 4 | Advanced type handling |
| Unit tests for schema generation | Dev | 4 | Test suite |

### Sprint 2: Tool Execution (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `ToolExecutor` with timeout | Dev | 6 | Execution engine |
| Argument validation | Dev | 4 | Schema-based validation |
| Output serialization | Dev | 3 | JSON-safe output |
| System tools: read/write/list files | Dev | 5 | File tools |
| System tool: `execute_python` sandbox | Dev | 8 | Safe code execution |
| `ToolCallHandler` for conversation injection | Dev | 6 | Full lifecycle |

### Sprint 3: Integration & Hardening (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Integrate tools with ModelHarness query | TL | 4 | End-to-end flow |
| Tool versioning + migration support | Dev | 5 | Version manager |
| Rate limiting per tool | Dev | 3 | Token bucket |
| Error recovery: retry, graceful degradation | Dev | 4 | Resilience |
| E2E tests: multi-tool conversations | Dev | 6 | Integration tests |
| Documentation with usage examples | TL | 4 | Tool developer guide |

---

## 6. Security Architecture

### 6.1 Sandbox Layers

```
┌──────────────────────────────────┐
│         Application Layer         │
│  ┌────────────────────────────┐  │
│  │   Tool Validation Layer    │  │  ← Schema check, arg validation
│  ├────────────────────────────┤  │
│  │   Execution Sandbox        │  │  ← Timeout, memory limit
│  ├────────────────────────────┤  │
│  │   Python Sandbox (exec)    │  │  ← Restricted builtins, no imports
│  ├────────────────────────────┤  │
│  │   OS-Level Isolation       │  │  ← Subprocess with user/group (Future)
│  └────────────────────────────┘  │
└──────────────────────────────────┘
```

### 6.2 Dangerous Operations

| Operation | Allowed? | Safeguard |
|-----------|----------|-----------|
| Read files in workspace | Yes | Path resolution + directory check |
| Write files in workspace | Yes | Confirmation required |
| Read files outside workspace | No | Path traversal guard |
| Execute arbitrary Python | Yes | Restricted builtins, no imports |
| Network requests | No (Phase 2) | Phase 7 with approval |
| Delete files | No | Not exposed |
| System commands | No | Not exposed |

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| Python sandbox escape | Low | Critical | Multiple isolation layers; code review of sandbox |
| Schema gen produces invalid JSON Schema | Medium | Medium | Validate generated schema against JSON Schema draft 2020-12 |
| Tool timeout blocks other requests | Low | High | Per-tool timeout using asyncio.wait_for |
| Model hallucinates tool arguments | Medium | Medium | Schema validation catches mismatches; return clear error |
| Recursive tool calls (tool calls tool) | Low | Medium | Max recursion depth = 3; circuit breaker |

---

## 8. Acceptance Criteria

### Tool Registration & Schema Generation
- [ ] **AC-2.1**: `@tool_registry.register` decorator applied to a function with type hints generates a valid JSON Schema (Draft 2020-12) — validated by `jsonschema` library
- [ ] **AC-2.2**: Function `def search(query: str, limit: int = 10) -> list[dict]` generates schema with `query` as required string, `limit` as optional integer with default 10
- [ ] **AC-2.3**: `ToolRegistry.list_tools()` returns all registered tools; `list_tools(tags=["io"])` returns only tools tagged "io"
- [ ] **AC-2.4**: `ToolRegistry.openai_tools()` produces output matching OpenAI function-calling format exactly: `[{"type": "function", "function": {"name": "...", "description": "...", "parameters": {...}}}]`
- [ ] **AC-2.5**: Registering 100 tools and calling `get(name)` for each returns correct `Tool` object in under 1ms per lookup

### Tool Execution
- [ ] **AC-2.6**: Synchronous tool executes and returns result within timeout_sec (default 30s); exceeded timeout raises `ToolTimeoutError` with tool name and limit
- [ ] **AC-2.7**: Async tool (`async def`) is detected via `inspect.iscoroutinefunction` and awaited correctly
- [ ] **AC-2.8**: Tool execution logs input arguments and output at DEBUG level (output truncated at 1000 chars to avoid log bloat)
- [ ] **AC-2.9**: Tool returns a Python exception → error wrapped in `ToolExecutionError` with original traceback preserved in metadata

### Security Sandbox
- [ ] **AC-2.10**: File-read tool restricted to workspace directory: `read_file("../../../etc/passwd")` raises `PathTraversalError`
- [ ] **AC-2.11**: Code-execution tool runs in isolated subprocess with: no network, restricted builtins (`__import__` disabled), memory limit 256MB, CPU time limit 10s
- [ ] **AC-2.12**: Malicious payload test suite (10 known Python sandbox escape vectors) — all blocked, none result in host code execution
- [ ] **AC-2.13**: `requires_confirmation=True` tool: execution pauses, returns `ConfirmationRequired` status; resumes only after explicit approval signal

### Tool Result Injection
- [ ] **AC-2.14**: Model requests tool call → tool executes → result injected as `{"role": "tool", "tool_call_id": "...", "content": "..."}` — message array validates against OpenAI format
- [ ] **AC-2.15**: 100 consecutive tool-call roundtrips produce correct message ordering (assistant → tool → assistant → tool → ...) with no dropped or duplicated messages
- [ ] **AC-2.16**: Parallel tool calls: model requests 3 tools simultaneously → all 3 execute concurrently → all 3 results injected before next model turn

### Tool Versioning
- [ ] **AC-2.17**: Register `my_tool@1.0.0` and `my_tool@2.0.0` — both accessible independently via `get(name, version)`
- [ ] **AC-2.18**: `get("my_tool")` without version returns latest semver (2.0.0)
- [ ] **AC-2.19**: Agent configured with `my_tool@1.0.0` continues using v1 after v2 is registered — no breaking change

### Rate Limiting
- [ ] **AC-2.20**: Tool with `rate_limit_rpm=10` — 11th call within 60s window returns `RateLimitExceededError` with retry_after timestamp
- [ ] **AC-2.21**: Rate limit counter resets correctly at 60s boundary (test with time mock)

### Integration Handoff
- [ ] **AC-2.22**: Phase 3 (Agent Framework) receives `ToolRegistry` and `ToolExecutor` as injectable dependencies with documented interfaces
- [ ] **AC-2.23**: All tools are discoverable by tag — Phase 6 (Skills Library) can query `list_tools(tags=["code"])` to build code-review skill

---

*End of Phase 2 PRD. Next: Phase 3 — Agent Framework.*
