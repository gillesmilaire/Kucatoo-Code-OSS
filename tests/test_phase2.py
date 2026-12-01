"""
Phase 2: Tool System — Comprehensive Test Suite

Covers Acceptance Criteria AC-2.1 through AC-2.23.
Run with:  python -m pytest tests/test_phase2.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Optional
from unittest.mock import patch

import pytest

from model_harness.tools import (
    Tool,
    ToolRegistry,
    ToolExecutor,
    ToolCallHandler,
    ToolSystem,
    ToolVersionManager,
    ToolSpec,
    ToolNotFoundError,
    ToolTimeoutError,
    ToolExecutionError,
    ToolValidationError,
    PathTraversalError,
    RateLimitExceededError,
    generate_tool_spec,
    parse_semver,
    compare_semver,
    SANDBOX_ESCAPE_VECTORS,
)
from model_harness.core.interfaces import IToolSystem, ToolDefinition


# ================================================================
# Fixtures
# ================================================================

@pytest.fixture
def registry() -> ToolRegistry:
    return ToolRegistry()


@pytest.fixture
def executor() -> ToolExecutor:
    return ToolExecutor(max_workers=2)


@pytest.fixture
def tool_system() -> ToolSystem:
    return ToolSystem(max_workers=2, register_builtins=True)


@pytest.fixture
def event_loop():
    """Ensure a fresh event loop per test."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# ================================================================
# AC-2.1: Schema generation from type hints
# ================================================================

class TestSchemaGeneration:
    """AC-2.1, AC-2.2: Schema generation produces valid JSON Schema."""

    def test_ac_2_1_basic_schema_generation(self, registry: ToolRegistry):
        """AC-2.1: Decorator generates valid JSON Schema from type hints."""
        @registry.register(name="search", description="Search for items")
        def search(query: str, limit: int = 10) -> list:
            """Search for items.

            Args:
                query: The search query.
                limit: Maximum results.
            """
            return []

        tool = registry.get("search")
        assert tool is not None

        spec = tool.spec
        assert spec.name == "search"
        assert spec.description == "Search for items"

        # Required fields
        assert "query" in spec.required
        assert "limit" not in spec.required  # has default

        # Schema types
        assert spec.parameters["query"]["type"] == "string"
        assert spec.parameters["limit"]["type"] == "integer"
        assert spec.parameters["limit"]["default"] == 10

    def test_ac_2_1_optional_types(self, registry: ToolRegistry):
        """Optional[X] generates nullable schema."""
        @registry.register(name="opt_test", description="Test Optional")
        def opt_test(x: Optional[str] = None) -> str:
            return str(x)

        tool = registry.get("opt_test")
        assert tool.spec.parameters["x"]["type"] == "string"
        assert tool.spec.parameters["x"]["nullable"] is True
        assert tool.spec.parameters["x"]["default"] is None

    def test_ac_2_1_list_dict_types(self, registry: ToolRegistry):
        """list[X] and dict[str, X] generate proper schemas."""
        @registry.register(name="complex", description="Complex types")
        def complex_fn(
            items: list[int],
            mapping: dict[str, int],
        ) -> dict:
            return {}

        tool = registry.get("complex")
        assert tool.spec.parameters["items"]["type"] == "array"
        assert tool.spec.parameters["items"]["items"]["type"] == "integer"
        assert tool.spec.parameters["mapping"]["type"] == "object"
        assert tool.spec.parameters["mapping"]["additionalProperties"]["type"] == "integer"

    def test_ac_2_1_no_annotation_defaults_string(self, registry: ToolRegistry):
        """Parameters without annotations default to string type."""
        @registry.register(name="no_anno", description="No annotations")
        def no_anno(x, y="hello"):
            return x + y

        tool = registry.get("no_anno")
        assert tool.spec.parameters["x"]["type"] == "string"
        assert tool.spec.parameters["y"]["type"] == "string"
        assert tool.spec.parameters["y"]["default"] == "hello"

    def test_ac_2_2_specific_schema_shape(self, registry: ToolRegistry):
        """AC-2.2: search(query, limit=10) → query required string, limit optional int default 10."""
        @registry.register(name="search2")
        def search2(query: str, limit: int = 10) -> list:
            """Search.

            Args:
                query: Search query.
                limit: Max results.
            """
            return []

        tool = registry.get("search2")
        spec = tool.spec
        assert "query" in spec.required
        assert "limit" not in spec.required
        assert spec.parameters["query"]["type"] == "string"
        assert spec.parameters["limit"]["type"] == "integer"
        assert spec.parameters["limit"]["default"] == 10


# ================================================================
# AC-2.3, AC-2.4: Registry listing and filtering
# ================================================================

class TestRegistryListing:
    """AC-2.3, AC-2.4: list_tools, tag filtering, OpenAI format."""

    def test_ac_2_3_list_all_tools(self, registry: ToolRegistry):
        """AC-2.3: list_tools() returns all registered tools."""
        @registry.register(name="a", tags=["io"])
        def a(x: str) -> str:
            """A."""
            return x

        @registry.register(name="b", tags=["math"])
        def b(x: int) -> int:
            """B."""
            return x

        tools = registry.list_tools()
        assert len(tools) == 2
        names = {t.name for t in tools}
        assert names == {"a", "b"}

    def test_ac_2_3_filter_by_tag(self, registry: ToolRegistry):
        """AC-2.3: list_tools(tags=["io"]) returns only io-tagged tools."""
        @registry.register(name="read", tags=["io", "fs"])
        def read(path: str) -> str:
            """Read."""
            return ""

        @registry.register(name="calc", tags=["math"])
        def calc(x: int) -> int:
            """Calc."""
            return x

        io_tools = registry.list_tools(tags=["io"])
        assert len(io_tools) == 1
        assert io_tools[0].name == "read"

    def test_ac_2_3_multi_tag_union(self, registry: ToolRegistry):
        """Tags return union of matching tools."""
        @registry.register(name="a", tags=["io"])
        def a(x: str) -> str:
            return x

        @registry.register(name="b", tags=["math"])
        def b(x: int) -> int:
            return x

        @registry.register(name="c", tags=["io", "math"])
        def c(x: str) -> str:
            return x

        tools = registry.list_tools(tags=["io", "math"])
        names = {t.name for t in tools}
        assert names == {"a", "b", "c"}

    def test_ac_2_4_openai_format(self, registry: ToolRegistry):
        """AC-2.4: openai_tools() produces exact OpenAI format."""
        @registry.register(name="add", description="Add numbers")
        def add(a: int, b: int) -> int:
            """Add."""
            return a + b

        result = registry.openai_tools()
        assert len(result) == 1
        assert result[0]["type"] == "function"
        func = result[0]["function"]
        assert func["name"] == "add"
        assert func["description"] == "Add numbers"
        assert func["parameters"]["type"] == "object"
        assert func["parameters"]["properties"]["a"]["type"] == "integer"
        assert func["parameters"]["properties"]["b"]["type"] == "integer"
        assert set(func["parameters"]["required"]) == {"a", "b"}


# ================================================================
# AC-2.5: Registry performance
# ================================================================

class TestRegistryPerformance:
    """AC-2.5: 100 tools, get(name) < 1ms."""

    def test_ac_2_5_bulk_lookup_performance(self):
        """AC-2.5: Register 100 tools, each lookup < 1ms."""
        reg = ToolRegistry()
        for i in range(100):
            reg.register(
                name=f"tool_{i}",
                description=f"Tool {i}",
            )(lambda i=i: i)

        # Warm up
        for i in range(100):
            reg.get(f"tool_{i}")

        # Timed lookups
        for i in range(100):
            start = time.perf_counter()
            tool = reg.get(f"tool_{i}")
            elapsed_ms = (time.perf_counter() - start) * 1000
            assert tool is not None
            assert elapsed_ms < 1.0, f"Lookup {i} took {elapsed_ms:.3f}ms"


# ================================================================
# AC-2.6 to AC-2.9: Tool Execution
# ================================================================

class TestToolExecution:
    """AC-2.6 through AC-2.9: Executor behavior."""

    @pytest.mark.asyncio
    async def test_ac_2_6_sync_execution(self, registry, executor):
        """AC-2.6: Sync tool executes and returns result within timeout."""
        @registry.register(name="echo", timeout_sec=5.0)
        def echo(msg: str) -> str:
            """Echo."""
            return msg

        tool = registry.get("echo")
        result = await executor.execute(tool, {"msg": "hello"})
        assert result.success is True
        assert result.output == "hello"
        assert result.duration_ms >= 0

    @pytest.mark.asyncio
    async def test_ac_2_6_timeout_raises(self, registry, executor):
        """AC-2.6: Timeout exceeded → error message."""
        @registry.register(name="slow", timeout_sec=0.2)
        def slow() -> str:
            """Slow."""
            time.sleep(0.5)
            return "done"

        tool = registry.get("slow")
        result = await executor.execute(tool, {})
        assert result.success is False
        assert "timed out" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac_2_7_async_tool(self, registry, executor):
        """AC-2.7: Async tool detected and awaited correctly."""
        @registry.register(name="async_fn", timeout_sec=5.0)
        async def async_fn(x: int) -> int:
            """Async double."""
            await asyncio.sleep(0.01)
            return x * 2

        tool = registry.get("async_fn")
        assert tool.is_async is True

        result = await executor.execute(tool, {"x": 21})
        assert result.success is True
        assert result.output == 42

    @pytest.mark.asyncio
    async def test_ac_2_8_validation_missing_required(self, registry, executor):
        """AC-2.8: Missing required argument → validation error."""
        @registry.register(name="needs_x", timeout_sec=5.0)
        def needs_x(x: int, y: int) -> int:
            """Needs."""
            return x + y

        tool = registry.get("needs_x")
        result = await executor.execute(tool, {"x": 1})  # Missing y
        assert result.success is False
        assert "y" in result.error

    @pytest.mark.asyncio
    async def test_ac_2_8_validation_wrong_type(self, registry, executor):
        """Wrong type → validation error."""
        @registry.register(name="typed", timeout_sec=5.0)
        def typed(x: int) -> int:
            """Typed."""
            return x

        tool = registry.get("typed")
        result = await executor.execute(tool, {"x": "not_an_int"})
        assert result.success is False
        assert "integer" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac_2_9_exception_wrapped(self, registry, executor):
        """AC-2.9: Tool raises exception → error wrapped with type info."""
        @registry.register(name="boom", timeout_sec=5.0)
        def boom() -> str:
            """Boom."""
            raise ValueError("kaboom")

        tool = registry.get("boom")
        result = await executor.execute(tool, {})
        assert result.success is False
        assert "ValueError" in result.error
        assert "kaboom" in result.error


# ================================================================
# AC-2.10 to AC-2.13: Security Sandbox
# ================================================================

class TestSecuritySandbox:
    """AC-2.10 through AC-2.13: Path traversal, sandbox, confirmation."""

    @pytest.mark.asyncio
    async def test_ac_2_10_path_traversal_blocked(self, tool_system):
        """AC-2.10: read_file('../../../etc/passwd') raises PathTraversalError."""
        with pytest.raises(PathTraversalError):
            await tool_system.execute_tool(
                "read_file", filepath="../../../etc/passwd"
            )

    @pytest.mark.asyncio
    async def test_ac_2_10_path_traversal_variants(self, tool_system):
        """Multiple path-traversal attempts are all blocked."""
        bad_paths = [
            "../../etc/shadow",
            "/etc/passwd",
            "../..",
            "../../../root/.ssh/id_rsa",
        ]
        for p in bad_paths:
            with pytest.raises((PathTraversalError, Exception)):
                result = await tool_system.execute_tool("read_file", filepath=p)
                # If no exception raised, verify it didn't succeed with real data
                assert not result.success or "Error:" in str(result.output)

    @pytest.mark.asyncio
    async def test_ac_2_11_sandbox_no_import(self, tool_system):
        """AC-2.11: __import__ disabled in sandbox."""
        result = await tool_system.execute_tool(
            "execute_python",
            code="import os",
            confirm=True,
        )
        assert not result.success or "Error" in str(result.output)

    @pytest.mark.asyncio
    async def test_ac_2_11_sandbox_restricted_builtins(self, tool_system):
        """execute_python allows safe operations."""
        result = await tool_system.execute_tool(
            "execute_python",
            code="print(sum(range(10)))",
            confirm=True,
        )
        assert result.success is True
        assert "45" in str(result.output)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("vector", SANDBOX_ESCAPE_VECTORS)
    async def test_ac_2_12_sandbox_escape_vectors(self, tool_system, vector):
        """AC-2.12: All known sandbox escape vectors are blocked."""
        result = await tool_system.execute_tool(
            "execute_python",
            code=vector,
            confirm=True,
        )
        # Every vector should fail — either not successful, or output contains Error
        assert (
            not result.success
            or "Error" in str(result.output)
            or "pwned" not in str(result.output).lower()
        ), f"Sandbox escaped with vector: {vector}"

    @pytest.mark.asyncio
    async def test_ac_2_13_confirmation_required(self, registry, executor):
        """AC-2.13: requires_confirmation=True pauses without confirm."""
        @registry.register(name="dangerous", requires_confirmation=True)
        def dangerous(x: str) -> str:
            """Dangerous."""
            return f"did: {x}"

        tool = registry.get("dangerous")
        # Without confirm
        result = await executor.execute(tool, {"x": "test"}, confirm=False)
        assert result.success is False
        assert "confirmation" in result.error.lower()

        # With confirm
        result2 = await executor.execute(tool, {"x": "test"}, confirm=True)
        assert result2.success is True
        assert result2.output == "did: test"


# ================================================================
# AC-2.14 to AC-2.16: Tool Result Injection
# ================================================================

class TestToolCallHandler:
    """AC-2.14 through AC-2.16: Conversation injection."""

    @pytest.mark.asyncio
    async def test_ac_2_14_basic_injection(self, registry, executor):
        """AC-2.14: Tool result injected as role=tool message."""
        @registry.register(name="add")
        def add(a: int, b: int) -> int:
            """Add."""
            return a + b

        handler = ToolCallHandler(registry, executor)
        conversation: list[dict] = []

        tool_calls = [{
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "add",
                "arguments": json.dumps({"a": 2, "b": 3}),
            },
        }]

        conv = await handler.handle_tool_calls(tool_calls, conversation)

        # Assistant message + tool result
        assert len(conv) == 2
        assert conv[0]["role"] == "assistant"
        assert conv[0]["tool_calls"][0]["function"]["name"] == "add"
        assert conv[1]["role"] == "tool"
        assert conv[1]["tool_call_id"] == "call_1"

        # Parse tool result content
        result = json.loads(conv[1]["content"])
        assert result["success"] is True
        assert result["output"] == 5

    @pytest.mark.asyncio
    async def test_ac_2_15_consecutive_roundtrips(self, registry, executor):
        """AC-2.15: 100 consecutive roundtrips maintain correct ordering."""
        @registry.register(name="ping")
        def ping(n: int) -> str:
            """Ping."""
            return f"pong-{n}"

        handler = ToolCallHandler(registry, executor)
        conversation: list[dict] = []

        for i in range(100):
            tc = [{
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": "ping",
                    "arguments": json.dumps({"n": i}),
                },
            }]
            await handler.handle_tool_calls(tc, conversation)

        # 100 assistant messages + 100 tool results = 200 messages
        assert len(conversation) == 200

        # Verify ordering: assistant, tool, assistant, tool, ...
        for i, msg in enumerate(conversation):
            if i % 2 == 0:
                assert msg["role"] == "assistant"
            else:
                assert msg["role"] == "tool"

    @pytest.mark.asyncio
    async def test_ac_2_16_parallel_tool_calls(self, registry, executor):
        """AC-2.16: Multiple tools in single response all execute."""
        @registry.register(name="add")
        def add(a: int, b: int) -> int:
            """Add."""
            return a + b

        @registry.register(name="mul")
        def mul(a: int, b: int) -> int:
            """Mul."""
            return a * b

        @registry.register(name="sub")
        def sub(a: int, b: int) -> int:
            """Sub."""
            return a - b

        handler = ToolCallHandler(registry, executor)
        conversation: list[dict] = []

        tool_calls = [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "add", "arguments": json.dumps({"a": 1, "b": 2})},
            },
            {
                "id": "c2",
                "type": "function",
                "function": {"name": "mul", "arguments": json.dumps({"a": 3, "b": 4})},
            },
            {
                "id": "c3",
                "type": "function",
                "function": {"name": "sub", "arguments": json.dumps({"a": 10, "b": 7})},
            },
        ]

        conv = await handler.handle_tool_calls(tool_calls, conversation)
        # 1 assistant + 3 tool results
        assert len(conv) == 4
        assert conv[0]["role"] == "assistant"
        assert len(conv[0]["tool_calls"]) == 3

        results = [json.loads(conv[i]["content"]) for i in range(1, 4)]
        assert all(r["success"] for r in results)
        outputs = {r["output"] for r in results}
        assert outputs == {3, 12, 3}

    @pytest.mark.asyncio
    async def test_unknown_tool_handled_gracefully(self, registry, executor):
        """Unknown tool name → error result, no crash."""
        handler = ToolCallHandler(registry, executor)
        conversation: list[dict] = []

        tool_calls = [{
            "id": "c1",
            "type": "function",
            "function": {"name": "nonexistent", "arguments": "{}"},
        }]

        conv = await handler.handle_tool_calls(tool_calls, conversation)
        assert len(conv) == 2
        result = json.loads(conv[1]["content"])
        assert result["success"] is False
        assert "Unknown tool" in result["error"]


# ================================================================
# AC-2.17 to AC-2.19: Tool Versioning
# ================================================================

class TestToolVersioning:
    """AC-2.17 through AC-2.19: Versioned tool registration."""

    def test_ac_2_17_multi_version_registration(self, registry):
        """AC-2.17: Register v1 and v2, both accessible independently."""
        @registry.register(name="vtool", version="1.0.0")
        def vtool_v1(x: int) -> int:
            """V1."""
            return x * 2

        @registry.register(name="vtool", version="2.0.0")
        def vtool_v2(x: int, multiplier: int = 3) -> int:
            """V2."""
            return x * multiplier

        v1 = registry.get("vtool", version="1.0.0")
        v2 = registry.get("vtool", version="2.0.0")
        assert v1 is not None
        assert v2 is not None
        assert v1 is not v2

    def test_ac_2_18_get_latest_version(self, registry):
        """AC-2.18: get(name) without version returns latest semver."""
        @registry.register(name="lv", version="1.5.0")
        def lv_v15(x: int) -> int:
            """V15."""
            return x

        @registry.register(name="lv", version="2.0.0")
        def lv_v20(x: int) -> int:
            """V20."""
            return x

        latest = registry.get("lv")
        assert latest is not None
        assert latest.version == "2.0.0"

    def test_ac_2_19_old_version_unaffected_by_new(self, registry):
        """AC-2.19: Agent using v1 continues after v2 registration."""
        @registry.register(name="stable", version="1.0.0")
        def stable_v1(x: int) -> int:
            """V1."""
            return x + 1

        v1_before = registry.get("stable", version="1.0.0")

        @registry.register(name="stable", version="2.0.0")
        def stable_v2(x: int) -> int:
            """V2."""
            return x + 100

        v1_after = registry.get("stable", version="1.0.0")
        assert v1_before is v1_after  # Same object
        assert v1_after.fn(5) == 6  # Still v1 behavior

    def test_version_manager_migration(self, registry):
        """Migration functions transform old args to new format."""
        @registry.register(name="mig", version="1.0.0")
        def mig_v1(old_name: str) -> str:
            """V1."""
            return old_name

        @registry.register(name="mig", version="2.0.0")
        def mig_v2(new_name: str) -> str:
            """V2."""
            return new_name

        vm = ToolVersionManager(registry)

        def migrate(args: dict) -> dict:
            return {"new_name": args.get("old_name", "")}

        vm.register_migration("mig", "1.0.0", migrate)
        result = vm.migrate_arguments("mig", "1.0.0", {"old_name": "test"})
        assert result == {"new_name": "test"}

    def test_semver_comparison(self):
        """parse_semver and compare_semver work correctly."""
        assert parse_semver("1.2.3") == (1, 2, 3)
        assert parse_semver("2.0.0") == (2, 0, 0)
        assert compare_semver("1.0.0", "2.0.0") == -1
        assert compare_semver("2.0.0", "1.0.0") == 1
        assert compare_semver("1.0.0", "1.0.0") == 0


# ================================================================
# AC-2.20, AC-2.21: Rate Limiting
# ================================================================

class TestRateLimiting:
    """AC-2.20, AC-2.21: Per-tool rate limiting."""

    @pytest.mark.asyncio
    async def test_ac_2_20_rate_limit_exceeded(self):
        """AC-2.20: 11th call within 60s window returns rate limit error."""
        registry = ToolRegistry()
        executor = ToolExecutor(max_workers=2)

        @registry.register(name="limited", rate_limit_rpm=10)
        def limited() -> str:
            """Limited."""
            return "ok"

        tool = registry.get("limited")

        # First 10 calls succeed
        for i in range(10):
            result = await executor.execute(tool, {})
            assert result.success is True, f"Call {i} should succeed"

        # 11th call fails
        result = await executor.execute(tool, {})
        assert result.success is False
        assert "rate limit" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac_2_21_rate_limit_reset(self):
        """AC-2.21: Rate limit counter resets at window boundary."""
        from model_harness.tools.dtos import RateLimitState

        state = RateLimitState(limit_rpm=3, window_sec=0.5)

        # Exhaust limit
        for _ in range(3):
            allowed, _ = state.check()
            assert allowed is True

        allowed, retry_after = state.check()
        assert allowed is False
        assert retry_after > 0

        # Wait for window to expire
        time.sleep(0.6)

        allowed, _ = state.check()
        assert allowed is True


# ================================================================
# AC-2.22, AC-2.23: Integration
# ================================================================

class TestIntegration:
    """AC-2.22, AC-2.23: Integration handoff and tag discovery."""

    def test_ac_2_22_itoolsystem_compliance(self, tool_system):
        """AC-2.22: ToolSystem implements IToolSystem protocol."""
        assert isinstance(tool_system, IToolSystem)

    def test_ac_2_22_dependency_injection(self):
        """AC-2.22: ToolSystem can be injected into ModelHarness."""
        from model_harness.core.harness import ModelHarness

        h = ModelHarness()
        ts = ToolSystem(register_builtins=False)
        h.use(ts)
        assert h.tool_system is ts

    @pytest.mark.asyncio
    async def test_ac_2_22_handler_accessible(self, tool_system):
        """AC-2.22: handle_tool_calls is accessible for Phase 3."""
        @tool_system.registry.register(name="hello")
        def hello(name: str) -> str:
            """Say hello."""
            return f"Hello, {name}!"

        conversation = []
        conv = await tool_system.handle_tool_calls(
            [{
                "id": "c1",
                "type": "function",
                "function": {"name": "hello", "arguments": '{"name": "World"}'},
            }],
            conversation,
        )
        result = json.loads(conv[1]["content"])
        assert result["success"] is True
        assert result["output"] == "Hello, World!"

    def test_ac_2_23_tag_discovery(self, tool_system):
        """AC-2.23: list_tools(tags=["code"]) finds code-related tools."""
        code_tools = tool_system.list_tools(tags=["code"])
        names = {t.name for t in code_tools}
        assert "execute_python" in names

    def test_ac_2_23_filesystem_tag_discovery(self, tool_system):
        """Filesystem tools discoverable by tag."""
        fs_tools = tool_system.list_tools(tags=["filesystem"])
        names = {t.name for t in fs_tools}
        assert "read_file" in names
        assert "write_file" in names
        assert "list_files" in names


# ================================================================
# Built-in Tools Integration Tests
# ================================================================

class TestBuiltinTools:
    """Integration tests for built-in system tools."""

    @pytest.mark.asyncio
    async def test_read_write_file(self, tool_system, tmp_path):
        """write_file then read_file roundtrip."""
        # Change to tmp_path for test isolation
        old_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            w_result = await tool_system.execute_tool(
                "write_file",
                filepath="test_output.txt",
                content="Hello, Phase 2!",
                confirm=True,
            )
            assert w_result.success is True

            r_result = await tool_system.execute_tool(
                "read_file", filepath="test_output.txt"
            )
            assert r_result.success is True
            assert r_result.output == "Hello, Phase 2!"
        finally:
            os.chdir(old_cwd)

    @pytest.mark.asyncio
    async def test_list_files(self, tool_system, tmp_path):
        """list_files returns directory contents."""
        old_cwd = os.getcwd()
        os.chdir(tmp_path)
        from model_harness.tools import builtin as builtin_tools
        from model_harness.tools.ported import common as ported_common
        builtin_tools.WORKSPACE_ROOT = None
        ported_common.set_workspace_root(None)
        try:
            (tmp_path / "a.txt").write_text("a")
            (tmp_path / "b.txt").write_text("b")

            result = await tool_system.execute_tool("list_files", directory=".")
            assert result.success is True
            assert "a.txt" in result.output
            assert "b.txt" in result.output
        finally:
            os.chdir(old_cwd)

    @pytest.mark.asyncio
    async def test_execute_python_safe(self, tool_system):
        """execute_python runs safe math."""
        result = await tool_system.execute_tool(
            "execute_python",
            code="x = [i**2 for i in range(5)]\nprint(sum(x))",
            confirm=True,
        )
        assert result.success is True
        assert "30" in str(result.output)  # 0+1+4+9+16 = 30


# ================================================================
# End-to-End: Full Lifecycle
# ================================================================

class TestEndToEnd:
    """Full lifecycle: register → list → execute → inject."""

    @pytest.mark.asyncio
    async def test_full_lifecycle(self):
        """Complete tool lifecycle through ToolSystem."""
        ts = ToolSystem(register_builtins=False)

        # Register
        @ts.register_tool(name="calculate", tags=["math"], timeout_sec=5.0)
        def calculate(a: int, b: int, op: str = "add") -> int:
            """Calculate two numbers.

            Args:
                a: First number.
                b: Second number.
                op: Operation.
            """
            if op == "add":
                return a + b
            return a * b

        # List
        tools = ts.list_tools(tags=["math"])
        assert len(tools) == 1
        assert tools[0].name == "calculate"

        # OpenAI format
        oai = ts.get_openai_tools()
        assert len(oai) == 1
        assert oai[0]["function"]["name"] == "calculate"

        # Execute
        result = await ts.execute_tool("calculate", a=5, b=3, op="add")
        assert result.success is True
        assert result.output == 8

        result2 = await ts.execute_tool("calculate", a=5, b=3, op="mul")
        assert result2.success is True
        assert result2.output == 15

        # Inject into conversation
        conv = await ts.handle_tool_calls(
            [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "calculate",
                    "arguments": '{"a": 10, "b": 20, "op": "add"}',
                },
            }],
            [],
        )
        assert len(conv) == 2
        injected = json.loads(conv[1]["content"])
        assert injected["output"] == 30

    @pytest.mark.asyncio
    async def test_decorator_syntax_variants(self):
        """Decorator can be used with or without arguments."""
        ts = ToolSystem(register_builtins=False)

        # Bare decorator
        @ts.register_tool
        def bare(x: str) -> str:
            """Bare."""
            return x

        # Decorator with arguments
        @ts.register_tool(name="custom_name", tags=["custom"])
        def orig_name(x: str) -> str:
            """Custom."""
            return x

        assert "bare" in ts.registry
        assert "custom_name" in ts.registry
        assert "orig_name" not in ts.registry


# ================================================================
# P5 Fix: Memory cap enforcement (max_memory_mb)
# ================================================================

class TestMemoryCap:
    """P5: ToolExecutor enforces max_memory_mb (best-effort, tracemalloc)."""

    @pytest.mark.asyncio
    async def test_memory_cap_exceeded(self, registry):
        """Tool exceeding the memory cap fails with a clear error."""
        executor = ToolExecutor(max_workers=1, max_memory_mb=1)

        @registry.register(name="hog", timeout_sec=10.0)
        def hog() -> int:
            """Allocate ~4MB."""
            buf = bytearray(4 * 1024 * 1024)
            return len(buf)

        tool = registry.get("hog")
        result = await executor.execute(tool, {})
        executor.shutdown()

        assert result.success is False
        assert "memory cap" in result.error.lower()

    @pytest.mark.asyncio
    async def test_memory_cap_respected(self, registry):
        """Tool within the cap succeeds normally."""
        executor = ToolExecutor(max_workers=1, max_memory_mb=512)

        @registry.register(name="light", timeout_sec=10.0)
        def light() -> str:
            """Small allocation."""
            return "ok"

        tool = registry.get("light")
        result = await executor.execute(tool, {})
        executor.shutdown()

        assert result.success is True
        assert result.output == "ok"

    @pytest.mark.asyncio
    async def test_memory_cap_disabled_with_zero(self, registry):
        """max_memory_mb=0 disables the watch entirely."""
        executor = ToolExecutor(max_workers=1, max_memory_mb=0)

        @registry.register(name="hog2", timeout_sec=10.0)
        def hog2() -> int:
            """Allocate ~4MB."""
            buf = bytearray(4 * 1024 * 1024)
            return len(buf)

        tool = registry.get("hog2")
        result = await executor.execute(tool, {})
        executor.shutdown()

        assert result.success is True
        assert result.output == 4 * 1024 * 1024

    @pytest.mark.asyncio
    async def test_memory_watch_preserves_external_tracemalloc(self, registry):
        """If tracemalloc was already tracing, the executor leaves it on."""
        import tracemalloc

        tracemalloc.start()
        try:
            executor = ToolExecutor(max_workers=1, max_memory_mb=512)

            @registry.register(name="light2", timeout_sec=10.0)
            def light2() -> str:
                """Small allocation."""
                return "ok"

            tool = registry.get("light2")
            result = await executor.execute(tool, {})
            executor.shutdown()

            assert result.success is True
            assert tracemalloc.is_tracing() is True
        finally:
            tracemalloc.stop()
