#!/usr/bin/env python3
"""Generate the test control plane's secret import file (M2).

Assembles the test-specific values (test Clerk, test hook token + entitlement,
the personal-test org deploy token, test fly prefix/domain) plus PLACEHOLDERS
for the shared secrets that must be copied from the live control plane
(Google OAuth, ALLOWED_EMAILS, Alibaba DNS keys, DeepSeek shared-model key).

Fill the TODO values, then:
  flyctl secrets import -a kucatoo-code-test < test_cp_secrets.env
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

DEV = Path(__file__).resolve().parent

env = json.loads((DEV / "env_secrets.json").read_text(encoding="utf-8"))
test_cp = env["test"]["kucatoo-code"]
shared = json.loads((DEV / "test_hub_shared.json").read_text(encoding="utf-8"))
org_token = (DEV / "test_org_token.txt").read_text(encoding="utf-8").strip()
if org_token.startswith("FlyV1"):
    org_token = org_token[len("FlyV1"):].strip()

ent = dict(kv.split("=", 1) for kv in shared["ENTITLEMENT_API_KEYS"].split(","))
api_token = uuid.uuid4().hex + uuid.uuid4().hex

secrets = {
    "ENVIRONMENT": "test",
    "KUCATOO_REMOTE": "1",
    "API_TOKEN": api_token,
    "CLERK_PUBLISHABLE_KEY": test_cp["CLERK_PUBLISHABLE_KEY"],
    "CLERK_SECRET_KEY": test_cp["CLERK_SECRET_KEY"],
    "CLERK_REQUIRE_SIGNIN": "true",
    "FLY_API_TOKEN": org_token,
    "FLY_APP_ORG": "personal-test",
    "FLY_APP_PREFIX": "kucatoo-test-",
    "FLY_APP_DOMAIN": "test.kucatoo.ai",
    "FLY_OWN_APP": "kucatoo-code-test",
    "HOSTING_HOOK_TOKEN": shared["DEPLOY_HOOK_TOKEN"],
    "PAY_HUB_URL": "https://pay-test.kucatoo.ai",
    "PAY_HUB_API_KEY": ent["coder"],
    "PRODUCT": "coder",
    # --- copy these shared values from the LIVE control plane ---
    "GOOGLE_CLIENT_ID": "TODO",
    "GOOGLE_CLIENT_SECRET": "TODO",
    "ALLOWED_EMAILS": "TODO",
    "ALIBABA_ACCESS_KEY_ID": "TODO",
    "ALIBABA_ACCESS_KEY_SECRET": "TODO",
    "DEEPSEEK_API_KEY": "TODO",
}

lines = [f"{k}={v}" for k, v in secrets.items()]
(DEV / "test_cp_secrets.env").write_text(
    "\n".join(lines) + "\n", encoding="utf-8")
(DEV / "test_cp_api_token.txt").write_text(api_token, encoding="utf-8")

print("wrote test_cp_secrets.env")
print("API_TOKEN (operator ?token= login):", api_token)
print("TODO to fill from LIVE control plane: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, ALLOWED_EMAILS, ALIBABA_ACCESS_KEY_ID, ALIBABA_ACCESS_KEY_SECRET, DEEPSEEK_API_KEY")
