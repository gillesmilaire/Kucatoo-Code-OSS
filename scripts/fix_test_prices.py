#!/usr/bin/env python3
"""Fix the test price maps: the test Stripe account's real price IDs are
``price_1U7z8…`` (found by lookup_key), but the test hub + env_secrets.json
still reference the stale ``price_1U6…`` IDs. This updates both to the correct
test IDs and emits the import file for the test hub.
"""
from __future__ import annotations

import json
from pathlib import Path

DEV = Path(__file__).resolve().parent

product = {
    "coder": {
        "micro_monthly": "price_1U7z8WLHj4B38tEsxR957ZeG",
        "micro_quarterly": "price_1U7z8XLHj4B38tEsiFxYU0fw",
        "micro_annual": "price_1U7z8YLHj4B38tEsYlM5Qt3r",
        "basic_monthly": "price_1U7z8YLHj4B38tEsPMDp8Btr",
        "basic_quarterly": "price_1U7z8ZLHj4B38tEsWZtdsvpE",
        "basic_annual": "price_1U7z8ZLHj4B38tEsCPn4hNXL",
        "plus_monthly": "price_1U7z8aLHj4B38tEszzJ5MKLQ",
        "plus_quarterly": "price_1U7z8bLHj4B38tEsGlruOF0I",
        "plus_annual": "price_1U7z8bLHj4B38tEsa5Dc9NqP",
        "pro_monthly": "price_1U7z8cLHj4B38tEs2O0kKE3a",
        "pro_quarterly": "price_1U7z8cLHj4B38tEs3LfFWTWX",
        "pro_annual": "price_1U7z8dLHj4B38tEsobkIvCa2",
    }
}
bandwidth = {
    "monthly": {"medium": "price_1U7z8dLHj4B38tEsvdiHo722",
                "large": "price_1U7z8eLHj4B38tEsRACyei7b"},
    "quarterly": {"medium": "price_1U7z8fLHj4B38tEsotPKJEtm",
                  "large": "price_1U7z8fLHj4B38tEs1jXrPxsR"},
    "annual": {"medium": "price_1U7z8gLHj4B38tEswMr5UxwR",
               "large": "price_1U7z8hLHj4B38tEsiV5ZVy0A"},
}
storage = {
    "monthly": "price_1U7z8hLHj4B38tEshierUvOC",
    "quarterly": "price_1U7z8iLHj4B38tEsnLC0Vyl6",
    "annual": "price_1U7z8iLHj4B38tEs7VyeKp01",
}

# 1. Update env_secrets.json's test section.
env_path = DEV / "env_secrets.json"
env = json.loads(env_path.read_text(encoding="utf-8"))
tp = env["test"]["kucatoo-pay"]
tp["PRODUCT_PRICES"] = json.dumps(product)
tp["BANDWIDTH_PRICES"] = json.dumps(bandwidth)
tp["STORAGE_PRICES"] = json.dumps(storage)
env_path.write_text(json.dumps(env, indent=2), encoding="utf-8")

# 2. Emit the test hub import file (3 price secrets).
lines = [
    "PRODUCT_PRICES=" + json.dumps(product),
    "BANDWIDTH_PRICES=" + json.dumps(bandwidth),
    "STORAGE_PRICES=" + json.dumps(storage),
]
(DEV / "test_hub_prices.env").write_text(
    "\n".join(lines) + "\n", encoding="utf-8")

print("updated env_secrets.json test price maps")
print("wrote test_hub_prices.env for the test hub import")
