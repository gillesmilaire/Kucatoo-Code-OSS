"""Fix flake8 issues in skills source files."""

fixes = [
    # dtos.py line 242 - split long line
    (
        "model_harness/skills/dtos.py",
        ('            "composition_logic": self.composition_logic.value '
         'if isinstance(self.composition_logic, CompositionLogic) '
         'else str(self.composition_logic),'),
        ('            "composition_logic": (\n'
         '                self.composition_logic.value\n'
         '                if isinstance(self.composition_logic, CompositionLogic)\n'
         '                else str(self.composition_logic)\n'
         '            ),'),
    ),
]

# Fix unused imports
import_fixes = {
    "model_harness/skills/catalog.py": ("from typing import Optional\n", ""),
    "model_harness/skills/executor.py": (
        "from model_harness.skills.dtos import SkillTimeoutError\n",
        "",
    ),
    "model_harness/skills/registry.py": ("from typing import Any\n", ""),
}

for filepath, old, new in fixes:
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()
    content = content.replace(old, new)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"Fixed long line in {filepath}")

for filepath, old_line, new_line in import_fixes.items():
    with open(filepath, "r", encoding="utf-8") as f:
        lines = f.readlines()
    new_lines = []
    for line in lines:
        if line.strip() == old_line.strip():
            print(f"Removed unused import from {filepath}: {line.strip()}")
            continue
        new_lines.append(line)
    with open(filepath, "w", encoding="utf-8") as f:
        f.writelines(new_lines)

print("Done!")
