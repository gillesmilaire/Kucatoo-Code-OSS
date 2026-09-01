#!/usr/bin/env python3
"""Emergency: restore the LIVE hub's env-specific secrets from env_secrets.json.

The live hub's STRIPE_SECRET_KEY / STRIPE_WEBHOOK_SECRET / PRODUCT_PRICES /
ENVIRONMENT are currently the TEST values (a "Switch to test" repointed them).
This emits a .env with the LIVE values for re-import.
"""
from __future__ import annotations

import json
from pathlib import Path

DEV = Path(r"F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev\scripts")
env = json.loads((DEV / "env_secrets.json").read_text(encoding="utf-8"))
live = env["live"]["kucatoo-pay"]

lines = [
    "ENVIRONMENT=production",
    "STRIPE_SECRET_KEY=" + live["STRIPE_SECRET_KEY"],
    "STRIPE_WEBHOOK_SECRET=" + live["STRIPE_WEBHOOK_SECRET"],
    "PRODUCT_PRICES=" + live["PRODUCT_PRICES"],
]
(DEV / "live_restore.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("wrote live_restore.env")
print("keys restored: ENVIRONMENT, STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, PRODUCT_PRICES")
