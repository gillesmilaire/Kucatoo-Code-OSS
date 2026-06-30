"""Quick check for kimi references across harness files."""
import pathlib, json

root = pathlib.Path("guidance-library")
results = {}
for md in sorted(root.glob("Model-Harness_*.md")):
    text = md.read_text(encoding="utf-8")
    old_k26 = text.count("kimi-k2.6")
    old_label = text.count("Kimi k2.6")
    new_k27 = text.count("kimi-k2.7-code")
    new_label = text.count("Kimi k2.7 Code")
    if old_k26 or old_label:
        results[md.name] = {
            "old_id": old_k26,
            "old_label": old_label,
            "new_id": new_k27,
            "new_label": new_label,
        }

print(json.dumps(results, indent=2))
