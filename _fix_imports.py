"""Fix remaining unused imports."""

import_fixes = [
    ("model_harness/skills/catalog.py", "from typing import Optional"),
    ("model_harness/skills/executor.py", "from model_harness.skills.dtos import SkillTimeoutError"),
    ("model_harness/skills/registry.py", "from typing import Any"),
]

for filepath, unused_line in import_fixes:
    with open(filepath, "r", encoding="utf-8") as f:
        lines = f.readlines()
    new_lines = [l for l in lines if l.strip() != unused_line]
    removed = len(lines) - len(new_lines)
    if removed:
        with open(filepath, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        print(f"Removed {removed} unused import(s) from {filepath}")
    else:
        print(f"No match found in {filepath}")

print("Done!")
