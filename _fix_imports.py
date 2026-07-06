"""Fix imports in test_phase6.py - add CompositionLogic, fix noqa placement."""
import re

filepath = "tests/test_phase6.py"
with open(filepath, "r", encoding="utf-8") as f:
    content = f.read()

# Replace the entire import block from "from model_harness" to "from model_harness.skills.system"
old_pattern = r"""from model_harness\.skills\.dtos import.*?from model_harness\.skills\.system import SkillLibrary\n(?:  # noqa: E402\n)?"""

new_imports = """from model_harness.skills.dtos import (  # noqa: E402
    CircularDependencyError,
    CompositionDepthExceededError,
    CompositionLogic,
    SkillDefinition,
    SkillNotFoundError,
    SkillParameter,
    SkillResult,
    SkillSignatureError,
    SkillType,
)
from model_harness.skills.registry import SkillRegistry, MAX_COMPOSITION_DEPTH  # noqa: E402
from model_harness.skills.executor import SkillExecutor, _render_template  # noqa: E402
from model_harness.skills.catalog import register_builtin_skills  # noqa: E402
from model_harness.skills.system import SkillLibrary  # noqa: E402
"""

content = re.sub(old_pattern, new_imports, content, count=1, flags=re.DOTALL)

# Fix line 866 - too long docstring
content = content.replace(
    "AC-6.16: TOOL skill with untrusted args executes via tool_system (sandbox is tool_system's responsibility).",
    "AC-6.16: TOOL skill with untrusted args routed via tool_system (sandbox=tool_sys).",
)

# Fix line 1116 - too long docstring
content = content.replace(
    "AC-6.23: Built-in catalog includes: code_review, summarizer, translator, data_analysis, debugger, file_organizer.",
    "AC-6.23: Built-in catalog includes: code_review, summarizer, translator,\\n        data_analysis, debugger, file_organizer.",
)

with open(filepath, "w", encoding="utf-8") as f:
    f.write(content)

print("Done! Verifying...")

# Verify
with open(filepath, "r", encoding="utf-8") as f:
    for i, line in enumerate(f, 1):
        if i >= 34 and i <= 50:
            print(f"{i:4d}: {line.rstrip()}")
        if len(line.rstrip()) > 120:
            print(f"LONG LINE {i} ({len(line.rstrip())} chars): {line.rstrip()[:80]}...")
