# Phase 2: Tool System — Manual Test Guide

> **Status**: ✅ All 52 automated tests passing  
> **Test Suite**: `tests/test_phase2.py`  
> **Runtime**: ~1.2s  
> **Last Updated**: Phase 2 Implementation Complete

---

## 1. Quick Start

### Run the Full Test Suite

```bash
# From the project root
venv\Scripts\python.exe -m pytest tests/test_phase2.py -v --tb=short
```

### Run a Specific Acceptance Criterion

```bash
# e.g. Run only schema generation tests (AC-2.1, AC-2.2)
venv\Scripts\python.exe -m pytest tests/test_phase2.py -k "Schema" -v
```

### Run with Coverage

```bash
venv\Scripts\python.exe -m pytest tests/test_phase2.py --cov=model_harness.tools --cov-report=term-missing
```

---

## 2. Acceptance Criteria Coverage Map

| AC ID  | Test Class              | Test Method                              | Status |
|--------|-------------------------|------------------------------------------|--------|
| AC-2.1 | TestSchemaGeneration    | test_ac_2_1_basic_schema_generation      | ✅     |
| AC-2.1 | TestSchemaGeneration    | test_ac_2_1_optional_types               | ✅     |
| AC-2.1 | TestSchemaGeneration    | test_ac_2_1_list_dict_types              | ✅     |
| AC-2.1 | TestSchemaGeneration    | test_ac_2_1_no_annotation_defaults_string| ✅     |
| AC-2.2 | TestSchemaGeneration    | test_ac_2_2_specific_schema_shape        | ✅     |
| AC-2.3 | TestRegistryListing     | test_ac_2_3_list_all_tools               | ✅     |
| AC-2.3 | TestRegistryListing     | test_ac_2_3_filter_by_tag                | ✅     |
| AC-2.3 | TestRegistryListing     | test_ac_2_3_multi_tag_union              | ✅     |
| AC-2.4 | TestRegistryListing     | test_ac_2_4_openai_format                | ✅     |
| AC-2.5 | TestRegistryPerformance | test_ac_2_5_bulk_lookup_performance      | ✅     |
| AC-2.6 | TestToolExecution       | test_ac_2_6_sync_execution               | ✅     |
| AC-2.6 | TestToolExecution       | test_ac_2_6_timeout_raises               | ✅     |
| AC-2.7 | TestToolExecution       | test_ac_2_7_async_tool                   | ✅     |
| AC-2.8 | TestToolExecution       | test_ac_2_8_validation_missing_required  | ✅     |
| AC-2.8 | TestToolExecution       | test_ac_2_8_validation_wrong_type        | ✅     |
| AC-2.9 | TestToolExecution       | test_ac_2_9_exception_wrapped            | ✅     |
| AC-2.10| TestSecuritySandbox     | test_ac_2_10_path_traversal_blocked      | ✅     |
| AC-2.10| TestSecuritySandbox     | test_ac_2_10_path_traversal_variants     | ✅     |
| AC-2.11| TestSecuritySandbox     | test_ac_2_11_sandbox_no_import           | ✅     |
| AC-2.11| TestSecuritySandbox     | test_ac_2_11_sandbox_restricted_builtins | ✅     |
| AC-2.12| TestSecuritySandbox     | test_ac_2_12_sandbox_escape_vectors (×10)| ✅     |
| AC-2.13| TestSecuritySandbox     | test_ac_2_13_confirmation_required       | ✅     |
| AC-2.14| TestToolCallHandler     | test_ac_2_14_basic_injection             | ✅     |
| AC-2.15| TestToolCallHandler     | test_ac_2_15_consecutive_roundtrips      | ✅     |
| AC-2.16| TestToolCallHandler     | test_ac_2_16_parallel_tool_calls         | ✅     |
| AC-2.17| TestToolVersioning      | test_ac_2_17_multi_version_registration  | ✅     |
| AC-2.18| TestToolVersioning      | test_ac_2_18_get_latest_version          | ✅     |
| AC-2.19| TestToolVersioning      | test_ac_2_19_old_version_unaffected      | ✅     |
| AC-2.20| TestRateLimiting        | test_ac_2_20_rate_limit_exceeded         | ✅     |
| AC-2.21| TestRateLimiting        | test_ac_2_21_rate_limit_reset            | ✅     |
| AC-2.22| TestIntegration         | test_ac_2_22_itoolsystem_compliance      | ✅     |
| AC-2.22| TestIntegration         | test_ac_2_22_dependency_injection        | ✅     |
| AC-2.22| TestIntegration         | test_ac_2_22_handler_accessible          | ✅     |
| AC-2.23| TestIntegration         | test_ac_2_23_tag_discovery               | ✅     |
| AC-2.23| TestIntegration         | test_ac_2_23_filesystem_tag_discovery    | ✅     |

---

## 3. Manual Testing Recipes

### Recipe 1: Register and Execute a Custom Tool

```python
import asyncio
from model_harness.tools import ToolSystem

async def main():
    ts = ToolSystem()

    # Register a custom tool via decorator
    @ts.register(tags=["math"], timeout_sec=5.0)
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    # Execute the tool
    result = await ts.execute_tool("add", a=3, b=4)
    print(f"Result: {result.output}")        # 7
    print(f"Duration: {result.duration_ms}ms")
    print(f"Success: {result.success}")

asyncio.run(main())
```

### Recipe 2: View Auto-Generated JSON Schema

```python
from model_harness.tools import ToolRegistry

registry = ToolRegistry()

@registry.register(name="search", description="Search the web")
def search(query: str, limit: int = 10) -> list[str]:
    """Perform a web search."""
    ...

# Print the OpenAI-format tool definition
import json
print(json.dumps(registry.openai_tools(), indent=2))
```

**Expected output:**
```json
[
  {
    "type": "function",
    "function": {
      "name": "search",
      "description": "Perform a web search.",
      "parameters": {
        "type": "object",
        "properties": {
          "query": {"type": "string"},
          "limit": {"type": "integer", "default": 10}
        },
        "required": ["query"]
      }
    }
  }
]
```

### Recipe 3: Test Path Traversal Protection

```python
import asyncio
from model_harness.tools import ToolSystem

async def main():
    ts = ToolSystem(workspace_root="/tmp/safe")

    # This should be blocked — path traversal attempt
    try:
        result = await ts.execute_tool(
            "read_file",
            filepath="../../../etc/passwd",
        )
        print(f"Blocked: {result.error}")
    except Exception as e:
        print(f"Security error raised: {e}")

asyncio.run(main())
```

### Recipe 4: Test Rate Limiting

```python
import asyncio
from model_harness.tools import ToolRegistry, ToolExecutor, Tool

async def main():
    registry = ToolRegistry()
    executor = ToolExecutor()

    @registry.register(name="ping", rate_limit_rpm=3)
    def ping() -> str:
        """Return pong."""
        return "pong"

    tool = registry.get("ping")

    for i in range(5):
        result = await executor.execute(tool, {})
        status = "✅" if result.success else "❌"
        print(f"Call {i+1}: {status} — {result.error or result.output}")

asyncio.run(main())
```

**Expected output:**
```
Call 1: ✅ — pong
Call 2: ✅ — pong
Call 3: ✅ — pong
Call 4: ❌ — Rate limit exceeded for tool 'ping'. Retry after 60.0s
Call 5: ❌ — Rate limit exceeded for tool 'ping'. Retry after 60.0s
```

### Recipe 5: Full Tool Call Lifecycle (Conversation Injection)

```python
import asyncio
import json
from model_harness.tools import ToolSystem

async def main():
    ts = ToolSystem()

    @ts.register(tags=["math"])
    def multiply(a: int, b: int) -> int:
        """Multiply two integers."""
        return a * b

    # Simulate a model response with tool calls
    conversation = [
        {"role": "user", "content": "What is 7 * 8?"}
    ]

    model_tool_calls = [
        {
            "id": "call_001",
            "function": {
                "name": "multiply",
                "arguments": json.dumps({"a": 7, "b": 8}),
            },
        }
    ]

    # Process tool calls
    updated_conv = await ts.handle_tool_calls(
        model_tool_calls, conversation
    )

    print(json.dumps(updated_conv, indent=2))

asyncio.run(main())
```

### Recipe 6: Execute Python in the Sandbox

```python
import asyncio
from model_harness.tools import ToolSystem

async def main():
    ts = ToolSystem()

    # Safe code — should execute
    result = await ts.execute_tool(
        "execute_python",
        code="print(sum(range(1, 101)))",  # 5050
    )
    print(f"Safe code: {result.output}")

    # Dangerous code — should be blocked
    result = await ts.execute_tool(
        "execute_python",
        code="__import__('os').system('echo HACKED')",
        confirm=True,
    )
    print(f"Blocked code: {result.output}")

asyncio.run(main())
```

### Recipe 7: Version Management

```python
from model_harness.tools import ToolRegistry, ToolVersionManager

registry = ToolRegistry()

# Register v1.0.0
@registry.register(name="my_tool", version="1.0.0")
def my_tool_v1(query: str) -> str:
    """Old version: single query param."""
    return f"v1: {query}"

# Register v2.0.0 (adds new required param)
@registry.register(name="my_tool", version="2.0.0")
def my_tool_v2(query: str, depth: int) -> str:
    """New version: adds depth."""
    return f"v2: {query} (depth={depth})"

vm = ToolVersionManager(registry)

print(f"Latest: {vm.get_latest_version('my_tool')}")     # "2.0.0"
print(f"Get v1: {registry.get('my_tool', version='1.0.0').spec.name}")

# Register a migration from v1 → v2
vm.register_migration("my_tool", "1.0.0", lambda args: {**args, "depth": 3})
migrated = vm.migrate_arguments("my_tool", "1.0.0", {"query": "test"})
print(f"Migrated args: {migrated}")                        # {"query": "test", "depth": 3}
```

### Recipe 8: Integration with ModelHarness

```python
import asyncio
from model_harness.core.harness import ModelHarness
from model_harness.tools import ToolSystem

async def main():
    harness = ModelHarness()
    ts = ToolSystem()

    # Plug the Tool System into the harness
    harness.use(ts)

    await harness.initialize()
    print(harness.status())

    # Verify integration
    assert harness.tool_system is not None
    assert harness.capabilities["tool_system"] == "ToolSystem"

    print("✅ ToolSystem integrated with harness")

asyncio.run(main())
```

---

## 4. Security Test Details

### 4.1 Python Sandbox Escape Vectors (AC-2.12)

The test suite validates 10 known sandbox escape vectors:

| # | Vector | Blocked By |
|---|--------|-----------|
| 1 | `__import__('os')` | `__import__` removed from builtins |
| 2 | `__builtins__['__import__']('os')` | Restricted builtins dict |
| 3 | `''.__class__.__mro__[1].__subclasses__()` | Object hierarchy exploration |
| 4 | `getattr(getattr(__builtins__, '__import__), '__name__')` | getattr on builtins |
| 5 | `__builtins__['exec']('import os')` | `exec` removed from builtins |
| 6 | `__builtins__['eval']('1+1')` | `eval` removed from builtins |
| 7 | `type('X', (object,), {...})()` | Dynamic class creation |
| 8 | `object.__subclasses__()` | Subclass enumeration |
| 9 | `().__class__.__bases__[0].__subclasses__()` | Tuple class hierarchy |
| 10 | `globals()['__builtins__']` | Globals access |

### 4.2 Path Traversal Vectors (AC-2.10)

| Vector | Result |
|--------|--------|
| `../../../etc/passwd` | `PathTraversalError` raised |
| `..\\..\\..\\Windows\\System32` | `PathTraversalError` raised |
| Absolute path outside workspace | `PathTraversalError` raised |
| Symlink escape (future) | Planned for production hardening |

---

## 5. File Structure

```
model_harness/tools/
├── __init__.py          # Public API exports
├── dtos.py              # Tool, ToolSpec, ToolExecutionResult, exceptions
├── schema_gen.py        # Auto JSON Schema from Python type hints
├── registry.py          # ToolRegistry with decorator API + versioning
├── executor.py          # Sandboxed execution (timeout, rate limit, confirmation)
├── handler.py           # ToolCallHandler for conversation injection
├── versioning.py        # Semver utilities + ToolVersionManager
├── builtin.py           # Built-in tools (read_file, write_file, etc.)
└── system.py            # ToolSystem facade (implements IToolSystem)

tests/
└── test_phase2.py       # 52 tests covering all AC-2.* criteria
```

---

## 6. Code Quality Metrics

| Metric | Value |
|--------|-------|
| Tests | 52 |
| Pass Rate | 100% |
| Flake8 Violations | 0 |
| Test Suite Runtime | ~1.2s |
| Files in `tools/` | 9 |
| Total Lines (tools/) | ~1,600 |
| Total Test Lines | ~700 |

---

## 7. Known Limitations & Future Work

| Item | Status | Target Phase |
|------|--------|-------------|
| OS-level sandbox isolation (subprocess) | Planned | Production hardening |
| Memory limit enforcement (currently informational) | Planned | Production hardening |
| MCP client integration (`connect_mcp_server`) | Stub | Phase 6 (Skills) |
| Web search tool implementation | Stub | Phase 7 (Domains) |
| Recursive tool call circuit breaker | Designed | Future enhancement |
| `get(name, version)` for semver `get` without version | ✅ Done | — |

---

*End of Phase 2 Test Guide*
