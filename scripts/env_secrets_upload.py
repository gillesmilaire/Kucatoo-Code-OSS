#!/usr/bin/env python3
"""Upload the {live: {...}, test: {...}} environment secret sets to the
control plane's /api/env/secrets (the test<->live switcher).

Usage:
  python scripts/env_secrets_upload.py <path-to-env-secrets.json> [--url URL]

  URL defaults to https://coder.kucatoo.ai. Auth is the operator API_TOKEN,
  read from the KUCATOO_API_TOKEN env var (or prompted if absent).

The file is the env_secrets.example.json template with real values filled in.
Secret VALUES are never printed — only the shape is echoed.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

# Load the repo-root .env so the operator token is picked up without needing
# to export it in the shell first.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("secrets_file", help="path to the env secrets JSON")
    ap.add_argument("--url", default=os.environ.get(
        "ENV_SWITCH_URL", "https://coder.kucatoo.ai"))
    args = ap.parse_args()

    with open(args.secrets_file, encoding="utf-8") as fh:
        payload = json.load(fh)

    live = payload.get("live")
    test = payload.get("test")
    if not isinstance(live, dict) or not isinstance(test, dict):
        print("error: the file must have 'live' and 'test' objects", file=sys.stderr)
        return 2

    token = (
        os.environ.get("KUCATOO_API_TOKEN")
        or os.environ.get("API_TOKEN")
        or os.environ.get("API_KEY")
        or getpass.getpass("operator API_TOKEN: ")
    )
    url = args.url.rstrip("/") + "/api/env/secrets"
    resp = requests.post(
        url,
        json={"live": live, "test": test},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    if resp.status_code >= 400:
        print(f"error: HTTP {resp.status_code}: {resp.text[:300]}", file=sys.stderr)
        return 1
    print("ok: env secrets saved")
    # Echo only the shape (app names + key names), never the values.
    for env_name, env_set in (("live", live), ("test", test)):
        print(f"  {env_name}: " + ", ".join(
            f"{app}[{','.join(sorted(keys))}]"
            for app, keys in env_set.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
