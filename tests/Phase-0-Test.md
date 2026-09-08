# Phase 0 — Foundation: Test Instructions

> **Phase**: H0 — Foundation & Architecture Vision  
> **Goal**: Verify the core skeleton imports, all data models validate, protocol interfaces exist, and the harness can be instantiated with no errors.  
> **Status**: ✅ All 42 tests passing  

---

## Prerequisites

1. **Python 3.11+** installed (`python --version`)
2. **Virtual environment** created and activated:
   ```bash
   # Windows
   venv\Scripts\activate

   # macOS / Linux
   source venv/bin/activate
   ```
3. **Dependencies installed**:
   ```bash
   pip install -r requirements.txt
   ```
4. **No API keys required** for Phase 0 — all tests are offline.

---

## Test Suite Overview

Phase 0 validates the **Acceptance Criteria** from `guidance-library/Model-Harness_0-FOUNDATION.md`:

| AC | Description | # Tests |
|----|-------------|---------|
| AC-0.1 | All 8 core abstractions have documented interface contracts | 1 |
| AC-0.2 | Phase dependency graph is acyclic | 1 |
| AC-0.3 | Each phase has distinct, non-overlapping scope | 1 |
| AC-0.5 | `requirements.txt` exists with pinned versions | 1 |
| AC-0.6 | "Hello world" — import and instantiate | 5 |
| AC-0.7 | Technology choices have migration paths documented | 1 |
| AC-0.8 | `ModelConfig` validates all providers from `Model-API.md` | 9 |
| AC-0.9 | `QueryRequest` and `QueryResponse` pass JSON Schema | 2 |
| AC-0.10 | Standardized error response format | 2 |
| Core | Harness lifecycle, module management, factory, DTOs | 19 |
| **Total** | | **42** |

---

## How to Run the Tests

### Option A: Full Suite (Recommended)

```bash
# From the project root, with venv activated
python -m pytest tests/test_phase0.py -v
```

**Expected output:**
```
42 passed in 0.2s
```

### Option B: With HTML Coverage Report

```bash
python -m pytest tests/test_phase0.py -v --cov=model_harness --cov-report=html
```

Then open `htmlcov/index.html` in your browser.

### Option C: Run a Single Test

```bash
python -m pytest tests/test_phase0.py::test_hello_world -v
```

---

## Manual Validation Steps

In addition to the automated tests, you can manually validate these items:

### 1. ✅ Import Check

```python
python -c "from model_harness import ModelHarness; print('✓ Import OK')"
```

**Expected:** `✓ Import OK`

### 2. ✅ Hello World Harness

```python
python -c "
from model_harness import ModelHarness
h = ModelHarness()
s = h.status()
print(f'Version:     {s[\"version\"]}')
print(f'Status:      {s[\"status\"]}')
print(f'Models:      {s[\"model_count\"]}')
print(f'Default:     {s[\"default_model\"]}')
"
```

**Expected output:**
```
Version:     1.0.0
Status:      not_initialized
Models:      5
Default:     kimi-k2.7-code
```

### 3. ✅ Provider Presets

```python
python -c "
from model_harness.core.config import (
    KIMI_K27_CODE, KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO, DEEPSEEK_V4_FLASH, GLM_52_CODE,
)
for m in [KIMI_K27_CODE, KIMI_K27_HIGHSPEED, DEEPSEEK_V4_PRO, DEEPSEEK_V4_FLASH, GLM_52_CODE]:
    print(f'{m.model_id:25s} | {m.provider:10s} | temp={m.temperature} | key={m.api_key_env}')
"
```

### 4. ✅ Factory Quick Start

```python
python -c "
from model_harness.factory import create_minimal_harness
h = create_minimal_harness()
print(f'Registered models: {list(h.registry.keys())}')
print(f'Provider mesh plugged in: {h.provider_mesh is not None}')
"
```

### 5. ✅ Plug-and-Play Module System

```python
python -c "
from model_harness import ModelHarness
h = ModelHarness()
print('Before:', {k: v for k, v in h.capabilities.items() if v is None})

class FakeMesh:
    async def query(self, p, **kw): yield 'ok'
    async def query_complete(self, p, **kw):
        from model_harness.core.interfaces import QueryResponse
        return QueryResponse()
    def get_available_models(self): return []
    async def health_check(self, mid): return True

h.use(FakeMesh())
print('After plug:', h.capabilities['provider_mesh'] is not None)
h.remove('provider_mesh')
print('After unplug:', h.provider_mesh is None)
"
```

---

## What Phase 0 Delivers

| Deliverable | File | Status |
|-------------|------|--------|
| Public API (`ModelHarness`, `HarnessConfig`, `QueryRequest`, `QueryResponse`, `HarnessError`) | `model_harness/__init__.py` | ✅ |
| Provider config dataclass + 7 presets | `model_harness/core/config.py` | ✅ |
| Protocol interfaces (8 abstractions) | `model_harness/core/interfaces.py` | ✅ |
| Central orchestrator with plug/unplug | `model_harness/core/harness.py` | ✅ |
| Factory functions (`create_minimal_harness`, etc.) | `model_harness/factory.py` | ✅ |
| Test suite (42 tests) | `tests/test_phase0.py` | ✅ |
| Phase-0-Test.md (this file) | `tests/Phase-0-Test.md` | ✅ |

---

## What Phase 0 Does NOT Include (Intentionally)

- ❌ Actual API calls to providers (Phase 1)
- ❌ Tool system / function calling (Phase 2)
- ❌ Agent reasoning loop (Phase 3)
- ❌ Memory systems / vector store (Phase 4)
- ❌ Workflow engine / scheduler (Phase 5)
- ❌ MCP skill/domain servers (Phases 6–7)
- ❌ User profiles (Phase 8)

These are stubbed as `None` in the capabilities dict — ready to be plugged in as later phases are implemented.

---

## Troubleshooting

| Issue | Fix |
|-------|-----|
| `ModuleNotFoundError: No module named 'model_harness'` | Activate venv: `venv\Scripts\activate` |
| `ImportError: cannot import name 'ModelHarness'` | Ensure Python ≥ 3.11 |
| Tests fail with encoding errors on Windows | Fixed — tests now use `encoding="utf-8"` |
| `pip install` fails | `python -m pip install --upgrade pip` first |

---

## Sign-Off Checklist

- [ ] All 42 automated tests pass
- [ ] Manual import check succeeds
- [ ] Harness status reports 5 models, version 1.0.0
- [ ] Factory `create_minimal_harness()` works
- [ ] Plug/unplug module system works
- [ ] Phase 1 PRD (`guidance-library/Model-Harness_1-PROVIDER-MESH.md`) is available for next phase

---

**Phase 0 is complete and ready for your validation.**  
Once you confirm all tests pass, we'll proceed to **Phase 1: Provider Mesh** (multi-provider routing, fallback, load balancing).
