"""Small, bounded, recursive redaction for activity and production evidence."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Iterable

_BEARER = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_STRIPE = re.compile(r"\b(?:sk_(?:live|test)_[A-Za-z0-9]+|whsec_[A-Za-z0-9]+)\b")
_ASSIGNMENT = re.compile(
    r"(?i)\b((?:api[_-]?key|token|secret|password)\s*[=:]\s*)([^\s,;]+)")
_SENSITIVE_KEY = re.compile(
    r"(?i)(?:^|_)(?:api[_-]?key|token|secret|password|authorization|cookie)(?:$|_)")
REDACTED = "[REDACTED]"

# Explicit control-plane credentials. No credential value is ever included in
# an error or result; these values are used only as literal redaction needles.
_CONTROL_PLANE_SECRETS = (
    "FLY_API_TOKEN", "FLY_ORG_TOKEN", "HOST_AUTHORITY_TOKEN",
    "HOSTING_HOOK_TOKEN", "KUCATOO_API_TOKEN", "API_TOKEN",
    "KUCATOO_WORKER_TOKEN", "CLERK_SECRET_KEY", "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET", "PAY_HUB_SECRET", "PAY_HUB_TOKEN",
    "PAY_HUB_API_KEY", "ALIYUN_ACCESS_KEY_ID", "ALIYUN_ACCESS_KEY_SECRET",
    "ALIBABA_ACCESS_KEY_ID", "ALIBABA_ACCESS_KEY_SECRET",
    "PRODUCTION_OPS_TEST_SECRET", "PRODUCTION_OPS_TEST_SECRETS",
)


def _secret_values(secrets: Iterable[Any] | None) -> list[str]:
    values = set()
    for value in secrets or ():
        if value is None:
            continue
        text = str(value)
        # Very short needles would redact ordinary prose. Real credentials are
        # longer; the explicit host-token path below still handles test tokens.
        if len(text) >= 3 and text not in (REDACTED, "Bearer [REDACTED]"):
            values.add(text)
    return sorted(values, key=len, reverse=True)[:100]


def redact_text(
    text: str,
    *,
    max_chars: int = 4000,
    secrets: Iterable[Any] | None = None,
    secret_values: Iterable[Any] | None = None,
) -> str:
    """Mask common and caller-supplied credentials and cap diagnostic text."""
    value = str(text or "")
    for secret in _secret_values(tuple(secrets or ()) + tuple(secret_values or ())):
        value = value.replace(secret, REDACTED)
    value = _BEARER.sub("Bearer [REDACTED]", value)
    value = _STRIPE.sub(REDACTED, value)
    value = _ASSIGNMENT.sub(r"\1[REDACTED]", value)
    if len(value) > max_chars:
        return value[:max(0, max_chars - 1)] + "…"
    return value


def redact_data(
    value: Any,
    *,
    secrets: Iterable[Any] | None = None,
    secret_values: Iterable[Any] | None = None,
    max_chars: int = 6000,
    max_depth: int = 8,
    max_items: int = 100,
) -> Any:
    """Return a bounded JSON-safe copy with sensitive keys and literals masked.

    Redaction is deliberately applied to both success and error structures. Raw
    objects, exception reprs, bytes, and arbitrarily deep containers never cross
    the evidence boundary.
    """
    needles = _secret_values(tuple(secrets or ()) + tuple(secret_values or ()))

    def clean(item: Any, depth: int) -> Any:
        if depth > max_depth:
            return "[TRUNCATED]"
        if item is None or isinstance(item, (bool, int, float)):
            return item
        if isinstance(item, bytes):
            item = item.decode("utf-8", errors="replace")
        if isinstance(item, str):
            result = item
            for secret in needles:
                result = result.replace(secret, REDACTED)
            return redact_text(result, max_chars=max_chars)
        if isinstance(item, Mapping):
            result = {}
            for index, (key, child) in enumerate(item.items()):
                if index >= max_items:
                    result["_truncated"] = True
                    break
                safe_key = redact_text(str(key), secrets=needles, max_chars=200)
                if _SENSITIVE_KEY.search(safe_key):
                    result[safe_key] = REDACTED
                else:
                    result[safe_key] = clean(child, depth + 1)
            return result
        if isinstance(item, (list, tuple, set, frozenset)):
            children = list(item)
            result = [clean(child, depth + 1) for child in children[:max_items]]
            if len(children) > max_items:
                result.append("[TRUNCATED]")
            return result
        return redact_text(str(item), secrets=needles, max_chars=max_chars)

    return clean(value, 0)


def configured_secret_values(row: Mapping[str, Any] | None = None) -> list[str]:
    """Literal configured credentials and an owned row's host token.

    ``PRODUCTION_OPS_TEST_SECRETS`` is a comma-separated test/deployment hook
    for app-specific secrets whose names do not look sensitive. It is never
    returned or logged.
    """
    values = []
    for name in _CONTROL_PLANE_SECRETS:
        value = os.environ.get(name)
        if not value:
            continue
        if name == "PRODUCTION_OPS_TEST_SECRETS":
            values.extend(part.strip() for part in value.split(",") if part.strip())
        else:
            values.append(value)
    # Include credential families without collecting unrelated configuration.
    for name, value in os.environ.items():
        upper = name.upper()
        credential_name = (
            upper == "API_KEY"
            or upper.endswith(("_SECRET", "_SECRET_KEY", "_API_TOKEN", "_API_KEY",
                               "_ACCESS_KEY_ID", "_ACCESS_KEY_SECRET"))
            or upper.startswith("KUCATOO_WORKER_TOKEN_")
        )
        if value and credential_name:
            values.append(value)
    if row and row.get("host_token"):
        values.append(str(row["host_token"]))
    return _secret_values(values)
