"""Alibaba Cloud DNS (alidns) client — per-instance public subdomains.

Creates/removes the CNAME record that maps ``<slug>.<domain>`` →
``<app>.fly.dev`` so a customer VM gets a ``*.kucatoo.ai`` hostname in
addition to its ``.fly.dev`` one. fly.io then issues the per-subdomain cert
(the existing ``add_certificate`` call) once the CNAME resolves.

Fail-open by design: when the Alibaba AccessKey pair / domain is unconfigured,
or any call fails, every function returns None/False and a provision or
destroy proceeds unchanged — DNS is an add-on, never a deploy blocker.

Auth: Alibaba Cloud RPC signature v1.0 (HMAC-SHA1) over an AccessKey pair.
Env: ``ALIBABA_ACCESS_KEY_ID`` / ``ALIBABA_ACCESS_KEY_SECRET`` (a RAM key
scoped to DNS only — AliyunDNSFullAccess) and ``FLY_APP_DOMAIN`` (the apex,
e.g. ``kucatoo.ai``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time
import uuid
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

_ENDPOINT = "https://alidns.aliyuncs.com"
_API_VERSION = "2015-01-09"
_TIMEOUT = 10


def configured() -> bool:
    """True when the AccessKey pair and apex domain are all set."""
    return bool(_key_id() and _key_secret() and _domain())


def _key_id() -> str:
    return (os.environ.get("ALIBABA_ACCESS_KEY_ID") or "").strip()


def _key_secret() -> str:
    return (os.environ.get("ALIBABA_ACCESS_KEY_SECRET") or "").strip()


def _domain() -> str:
    return (os.environ.get("FLY_APP_DOMAIN") or "").strip()


def _percent_encode(value: str) -> str:
    """RFC 3986 percent-encoding, unreserved ``~ - _ .`` kept literal."""
    return quote(str(value), safe="~-._")


def _sign(params: dict, secret: str) -> str:
    """Alibaba RPC signature v1.0: HMAC-SHA1 over the canonical query string."""
    canonical = "&".join(
        f"{_percent_encode(k)}={_percent_encode(params[k])}"
        for k in sorted(params)
    )
    string_to_sign = "GET&%2F&" + _percent_encode(canonical)
    digest = hmac.new(
        (secret + "&").encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _call(action: str, extra: dict) -> dict | None:
    """One signed GET to alidns. Returns the JSON body, or None (fail-open)."""
    if not configured():
        return None
    params: dict = {
        "Action": action,
        "Version": _API_VERSION,
        "Format": "JSON",
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
        "SignatureNonce": uuid.uuid4().hex,
        "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "AccessKeyId": _key_id(),
    }
    params.update(extra)
    params["Signature"] = _sign(params, _key_secret())
    try:
        resp = requests.get(_ENDPOINT, params=params, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        logger.warning("alidns %s call failed: %s", action, exc)
        return None
    if resp.status_code >= 400:
        logger.warning("alidns %s -> HTTP %s: %s",
                       action, resp.status_code, resp.text[:200])
        return None
    try:
        body = resp.json()
    except ValueError:
        logger.warning("alidns %s -> non-JSON response: %s",
                       action, resp.text[:200])
        return None
    if not isinstance(body, dict):
        return None
    # Alibaba reports business errors as HTTP 200 with a ``Code`` field.
    if body.get("Code"):
        logger.warning("alidns %s error: %s %s",
                       action, body.get("Code"), body.get("Message"))
        return None
    return body


def add_record(domain: str, rr: str, record_type: str, value: str) -> str | None:
    """Create one DNS record (CNAME/TXT/A) under ``domain``.

    Returns the record id (needed for the later delete) on success, else None.
    """
    if not configured() or not domain or not rr or not record_type or not value:
        return None
    body = _call("AddDomainRecord", {
        "DomainName": domain,
        "RR": rr,
        "Type": record_type,
        "Value": value,
    })
    return (body or {}).get("RecordId") or None


def create_subdomain_record(slug: str, app_name: str) -> str | None:
    """Create ``CNAME <slug>.<domain> → <app_name>.fly.dev``.

    Returns the record id (needed for the later delete) on success, else None.
    """
    domain = _domain()
    if not configured() or not slug or not app_name or not domain:
        return None
    body = _call("AddDomainRecord", {
        "DomainName": domain,
        "RR": slug,
        "Type": "CNAME",
        "Value": f"{app_name}.fly.dev",
    })
    return (body or {}).get("RecordId") or None


def delete_record(record_id: str) -> bool:
    """Delete a record by id; True on success."""
    if not configured() or not record_id:
        return False
    return bool(_call("DeleteDomainRecord", {"RecordId": record_id}))
