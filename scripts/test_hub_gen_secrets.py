#!/usr/bin/env python3
"""Generate the test hub's secret import file from env_secrets.json (M1).

Reads the ``test.kucatoo-pay`` env-specific secrets (Stripe + price maps) and
adds the shared test secrets (fresh DB, fresh hook token + entitlement keys,
test origins). Writes ``test_hub_secrets.env`` for
``flyctl secrets import -a kucatoo-pay-test``, and saves the generated shared
values to ``test_hub_shared.json`` for the test control plane (M2).
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

DEV = Path(__file__).resolve().parent

env = json.loads((DEV / "env_secrets.json").read_text(encoding="utf-8"))
test_pay = env["test"]["kucatoo-pay"]


def guid() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


shared = {
    "DEPLOY_HOOK_TOKEN": guid(),
    "ENTITLEMENT_API_KEYS": (
        f"coder={guid()},cloud={guid()},stores={guid()},kucatoo-cloud={guid()}"),
}

secrets = {
    "ENVIRONMENT": "test",
    "STARTER_MODE": "1",
    "DATABASE_URL": "sqlite:////data/starter.db",
    "STRIPE_API_VERSION": "2026-07-29.dahlia",
    "STRIPE_SECRET_KEY": test_pay["STRIPE_SECRET_KEY"],
    "STRIPE_WEBHOOK_SECRET": test_pay["STRIPE_WEBHOOK_SECRET"],
    "PRODUCT_PRICES": test_pay["PRODUCT_PRICES"],
    "BANDWIDTH_PRICES": test_pay["BANDWIDTH_PRICES"],
    "STORAGE_PRICES": test_pay["STORAGE_PRICES"],
    "ALLOWED_ORIGINS": "https://coder-test.kucatoo.ai,https://pay-test.kucatoo.ai",
    "DEPLOY_HOOK_URL": "https://coder-test.kucatoo.ai",
    "DEPLOY_HOOK_TOKEN": shared["DEPLOY_HOOK_TOKEN"],
    "ENTITLEMENT_API_KEYS": shared["ENTITLEMENT_API_KEYS"],
}

lines = [f"{k}={v}" for k, v in secrets.items()]
(DEV / "test_hub_secrets.env").write_text(
    "\n".join(lines) + "\n", encoding="utf-8")
(DEV / "test_hub_shared.json").write_text(
    json.dumps(shared, indent=2), encoding="utf-8")

print("wrote test_hub_secrets.env with", len(lines), "secrets")
print("wrote test_hub_shared.json (save for M2 test control plane)")
