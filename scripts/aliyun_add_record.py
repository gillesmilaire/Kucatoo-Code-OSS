#!/usr/bin/env python3
"""Add one Alibaba Cloud DNS record via the control plane's aliyun_dns client.

Reuses model_harness/web/aliyun_dns.py (Alibaba RPC signature v1.0). Reads the
AccessKey pair + apex domain from environment — on the fly control plane those
are already set; locally, export them first.

Usage:
    python scripts/aliyun_add_record.py pay A 66.241.124.201
    python scripts/aliyun_add_record.py pay AAAA 2a09:8280:1::17a:ead0:0

Env: ALIBABA_ACCESS_KEY_ID / ALIBABA_ACCESS_KEY_SECRET (RAM key, DNS-only)
     FLY_APP_DOMAIN (apex, e.g. kucatoo.ai — defaults to kucatoo.ai)
"""

from __future__ import annotations

import os
import sys

from model_harness.web.aliyun_dns import add_record, configured


def main() -> int:
    if not configured():
        sys.exit(
            "ERROR: Alibaba DNS not configured. Set ALIBABA_ACCESS_KEY_ID, "
            "ALIBABA_ACCESS_KEY_SECRET and FLY_APP_DOMAIN."
        )
    if len(sys.argv) != 4:
        sys.exit("usage: aliyun_add_record.py <rr> <type> <value>")

    rr, record_type, value = sys.argv[1], sys.argv[2], sys.argv[3]
    domain = (os.environ.get("FLY_APP_DOMAIN") or "kucatoo.ai").strip()

    record_id = add_record(domain, rr, record_type, value)
    if record_id:
        print(f"OK: {record_type} {rr}.{domain} -> {value} (record id {record_id})")
        return 0
    sys.exit(f"FAILED: could not add {record_type} {rr}.{domain} -> {value} "
             "(check the AccessKey pair and that the RR isn't already taken)")


if __name__ == "__main__":
    raise SystemExit(main())
