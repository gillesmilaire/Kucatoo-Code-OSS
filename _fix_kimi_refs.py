"""Fix kimi-k2.6 → kimi-k2.7-code in all harness files."""
import pathlib

root = pathlib.Path("guidance-library")

REPLACEMENTS = [
    # (old, new) pairs
    ('default_model: "kimi-k2.6"', 'default_model: "kimi-k2.7-code"'),
    ('id: "kimi-k2.6"', 'id: "kimi-k2.7-code"'),
    ('label: "Kimi k2.6"', 'label: "Kimi k2.7 Code"'),
    ('route_to: ["kimi-k2.6"]', 'route_to: ["kimi-k2.7-code"]'),
    ('"kimi-k2.6": 5.00', '"kimi-k2.7-code": 5.00'),
    ('| Kimi k2.6 | $0.001', '| Kimi k2.7 Code | $0.001'),
    ('| Kimi k2.6 | High temperature', '| Kimi k2.7 Code | High temperature'),
    ('| Kimi k2.6 | Creative, engaging', '| Kimi k2.7 Code | Creative, engaging'),
]

for md_file in sorted(root.glob("Model-Harness_*.md")):
    text = md_file.read_text(encoding="utf-8")
    original = text
    for old, new in REPLACEMENTS:
        if old in text and new not in text:
            text = text.replace(old, new)
    
    # Also clean up any remaining bare "kimi-k2.6" that wasn't caught
    # (only if kimi-k2.7-code already appears — meaning it's a model ID context)
    if "kimi-k2.7-code" in text and "kimi-k2.6" in text:
        text = text.replace("kimi-k2.6", "kimi-k2.7-code")
    
    # And any "Kimi k2.6" label that remains alongside "Kimi k2.7 Code"
    if "Kimi k2.7 Code" in text and "Kimi k2.6" in text:
        text = text.replace("Kimi k2.6", "Kimi k2.7 Code")
    
    if text != original:
        md_file.write_text(text, encoding="utf-8")
        print(f"Fixed: {md_file.name}")
    else:
        print(f"Clean: {md_file.name}")
