"""Single-pass fix: replace kimi-k2.6 → kimi-k2.7-code in ALL harness files.

This script reads each file, applies replacements, and writes back only if changed.
Designed to be idempotent — safe to re-run.
"""
import pathlib

ROOT = pathlib.Path("guidance-library")

# Ordered replacements: (old_text, new_text) — applied sequentially per file
REPLACEMENTS = [
    ('default_model: "kimi-k2.6"', 'default_model: "kimi-k2.7-code"'),
    ('id: "kimi-k2.6"', 'id: "kimi-k2.7-code"'),
    ('label: "Kimi k2.6"', 'label: "Kimi k2.7 Code"'),
    ('route_to: ["kimi-k2.6"]', 'route_to: ["kimi-k2.7-code"]'),
    ('"kimi-k2.6": 5.00', '"kimi-k2.7-code": 5.00'),
    ("| Kimi k2.6 | $0.001", "| Kimi k2.7 Code | $0.001"),
    ("| Kimi k2.6 | High temperature", "| Kimi k2.7 Code | High temperature"),
    ("| Kimi k2.6 | Creative, engaging", "| Kimi k2.7 Code | Creative, engaging"),
]

for md_file in sorted(ROOT.glob("Model-Harness_*.md")):
    original = md_file.read_text(encoding="utf-8")
    text = original
    
    for old, new in REPLACEMENTS:
        # Only replace if the OLD exists AND the NEW does NOT already exist
        # This prevents duplication from idempotent re-runs
        if old in text and new not in text:
            text = text.replace(old, new)
    
    if text != original:
        md_file.write_text(text, encoding="utf-8")
        # Report what changed
        changes = []
        if "kimi-k2.7-code" in text:
            changes.append("model_id→kimi-k2.7-code")
        if "Kimi k2.7 Code" in text:
            changes.append("label→Kimi k2.7 Code")
        print(f"FIXED: {md_file.name} ({', '.join(changes)})")
    else:
        print(f"  OK: {md_file.name} (no changes needed)")
