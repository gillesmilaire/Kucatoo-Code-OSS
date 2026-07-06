"""Fix the duplicate docstring on line 1113."""

filepath = "tests/test_phase6.py"
with open(filepath, "r", encoding="utf-8") as f:
    lines = f.readlines()

# Find and remove the old long docstring line (line 1113, 0-indexed 1112)
for i, line in enumerate(lines):
    if "code_review, summarizer, translator,\\n" in line:
        del lines[i]
        break

with open(filepath, "w", encoding="utf-8") as f:
    f.writelines(lines)

print("Fixed. Verifying...")
with open(filepath, "r", encoding="utf-8") as f:
    for i, line in enumerate(f, 1):
        if 1110 <= i <= 1116:
            print(f"{i:4d}: {line.rstrip()}")
