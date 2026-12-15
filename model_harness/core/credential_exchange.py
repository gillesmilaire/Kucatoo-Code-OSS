"""Encrypted credential exchange with atomic, non-logging import helpers.

Plaintext secrets never appear in exchange responses, logs, or backups. AES-GCM
provides confidentiality and integrity; a wrong passphrase or modified package
fails closed with the same generic error. The provider helpers are shared by the
commercial web app and the OSS command-line interface.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from dotenv import dotenv_values, set_key

from model_harness.core.provider_keys import (
    PROVIDER_BASE_URL_ENV,
    PROVIDER_KEY_ENV,
)

SCHEMA = "kucatoo.credentials.v1"
PLAIN_SCHEMA = "kucatoo.credentials.plain.v1"
PBKDF2_ITERATIONS = 600_000
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
MAX_ITEMS = 100
_INSTANCE_FIELDS = frozenset({
    "CLERK_PUBLISHABLE_KEY", "CLERK_SECRET_KEY", "FLY_API_TOKEN", "FLY_APP_ORG",
})


class CredentialExchangeError(ValueError):
    """Safe exchange error that never contains secret values."""


def _passphrase(value: Any) -> bytes:
    if not isinstance(value, str) or not 12 <= len(value) <= 1024:
        raise CredentialExchangeError(
            "passphrase must contain 12 to 1024 characters")
    return value.encode("utf-8")


def _key(passphrase: bytes, salt: bytes) -> bytes:
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt,
        iterations=PBKDF2_ITERATIONS,
    ).derive(passphrase)


def encrypt_package(kind: str, data: Any, passphrase: str) -> dict:
    """Encrypt one JSON value with fresh salt/nonce and authenticated metadata."""
    passphrase_bytes = _passphrase(passphrase)
    salt, nonce = os.urandom(16), os.urandom(12)
    plaintext = json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    ciphertext = AESGCM(_key(passphrase_bytes, salt)).encrypt(
        nonce, plaintext, SCHEMA.encode("ascii"),
    )
    return {
        "schema": SCHEMA,
        "kind": kind,
        "cipher": "AES-256-GCM",
        "kdf": {
            "name": "PBKDF2-HMAC-SHA256",
            "iterations": PBKDF2_ITERATIONS,
            "salt": base64.b64encode(salt).decode("ascii"),
        },
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "payload": base64.b64encode(ciphertext).decode("ascii"),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def decrypt_package(package: Any, passphrase: str, expected_kind: str) -> Any:
    """Authenticate and decrypt one bounded package without error-body leakage."""
    if not isinstance(package, dict):
        raise CredentialExchangeError("invalid credential package")
    if len(json.dumps(package)) > MAX_PACKAGE_BYTES:
        raise CredentialExchangeError("credential package is too large")
    if package.get("schema") != SCHEMA or package.get("kind") != expected_kind:
        raise CredentialExchangeError("unexpected credential package type")
    try:
        salt = base64.b64decode(package["kdf"]["salt"], validate=True)
        nonce = base64.b64decode(package["nonce"], validate=True)
        ciphertext = base64.b64decode(package["payload"], validate=True)
        iterations = int(package["kdf"]["iterations"])
        if len(salt) != 16 or len(nonce) != 12 or iterations != PBKDF2_ITERATIONS:
            raise ValueError("invalid KDF parameters")
        plaintext = AESGCM(_key(_passphrase(passphrase), salt)).decrypt(
            nonce, ciphertext, SCHEMA.encode("ascii"),
        )
        return json.loads(plaintext.decode("utf-8"))
    except CredentialExchangeError:
        raise
    except Exception as exc:
        raise CredentialExchangeError(
            "invalid passphrase or damaged credential package") from exc


def _text(value: Any, field: str, *, max_chars: int = 8192) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CredentialExchangeError(f"{field} must be a non-empty string")
    value = value.strip()
    if len(value) > max_chars or "\x00" in value or "\n" in value or "\r" in value:
        raise CredentialExchangeError(f"{field} is invalid")
    return value


def _base_url(value: Any) -> str | None:
    if value in (None, ""):
        return None
    value = _text(value, "base_url", max_chars=2048)
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.fragment):
        raise CredentialExchangeError("base_url must be an HTTP(S) URL without credentials")
    return value.rstrip("/")


def validate_provider_items(payload: Any, supported: Iterable[str]) -> list[dict]:
    """Validate every provider item before any database or file write occurs."""
    if not isinstance(payload, list) or not payload or len(payload) > MAX_ITEMS:
        raise CredentialExchangeError("provider package must contain 1 to 100 items")
    supported_set = set(supported)
    seen = set()
    clean = []
    for item in payload:
        if not isinstance(item, dict):
            raise CredentialExchangeError("invalid provider item")
        provider = _text(item.get("provider"), "provider", max_chars=80).lower()
        if provider not in supported_set:
            raise CredentialExchangeError("unsupported provider in package")
        if provider in seen:
            raise CredentialExchangeError("duplicate provider in package")
        seen.add(provider)
        base_url = _base_url(item.get("base_url"))
        if base_url is None:
            # Export the effective endpoint, not merely an optional env override.
            # Existing plaintext/encrypted packages with null also inherit the
            # provider default when imported.
            from model_harness.core.config import PROVIDER_BASE_URLS
            base_url = PROVIDER_BASE_URLS.get(provider)
        if base_url is None:
            raise CredentialExchangeError("provider has no configured base URL")
        clean.append({
            "provider": provider,
            "api_key": _text(item.get("api_key"), "api_key"),
            "base_url": base_url,
        })
    return clean


def instance_payload() -> dict:
    """Read only the explicitly supported Clerk/Fly fields for operator export."""
    values = {
        name: os.environ[name].strip()
        for name in sorted(_INSTANCE_FIELDS)
        if (os.environ.get(name) or "").strip()
    }
    if not values:
        raise CredentialExchangeError("no supported Clerk or Fly credentials are configured")
    return values


def validate_instance_payload(payload: Any) -> dict:
    if not isinstance(payload, dict) or not payload:
        raise CredentialExchangeError("instance package contains no credentials")
    if set(payload) - _INSTANCE_FIELDS:
        raise CredentialExchangeError("unsupported field in instance package")
    return {name: _text(payload[name], name) for name in sorted(payload)}


def _env_values(env_path: Path) -> dict[str, str]:
    if not env_path.exists():
        return {}
    return {
        name: value for name, value in dotenv_values(env_path).items()
        if value is not None
    }


def _backup_path(env_path: Path, prefix: str) -> Path:
    backup_dir = env_path.parent / "backups" / "credential-imports"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return backup_dir / f"{prefix}-{stamp}.json"


def _write_encrypted_backup(
    backup_path: Path,
    values: Mapping[str, str],
    passphrase: str,
) -> None:
    package = encrypt_package("pre_import_backup", dict(values), passphrase)
    with backup_path.open("x", encoding="utf-8") as handle:
        json.dump(package, handle, indent=2, sort_keys=True)
        handle.write("\n")
    try:
        os.chmod(backup_path, 0o600)
    except OSError:
        pass


def _atomic_env_update(
    env_path: Path,
    updates: Mapping[str, str],
    removals: Iterable[str],
    passphrase: str,
    environ: MutableMapping[str, str],
) -> dict:
    """Back up, write and verify a sibling, then replace the destination."""
    env_path = Path(env_path)
    previous = _env_values(env_path)
    removal_set = set(removals)
    merged = dict(previous)
    for name in removal_set:
        merged.pop(name, None)
    merged.update(updates)

    env_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = _backup_path(env_path, "pre-import")
    _write_encrypted_backup(backup_path, previous, passphrase)

    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(
            prefix=".credential-import-", dir=env_path.parent)
        os.close(fd)
        for name, value in merged.items():
            set_key(temporary, name, value, quote_mode="always")
        applied = _env_values(Path(temporary))
        if applied != merged:
            raise CredentialExchangeError("credential import verification failed")
        os.replace(temporary, env_path)
        temporary = None
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)

    for name in removal_set:
        environ.pop(name, None)
    environ.update(updates)
    return {
        "backup": backup_path.name,
        "previous": previous,
        "applied": merged,
    }


def apply_instance_payload(
    payload: dict,
    env_path: Path,
    passphrase: str,
) -> dict:
    """Merge Clerk/Fly values into .env atomically with an encrypted backup."""
    values = validate_instance_payload(payload)
    result = _atomic_env_update(env_path, values, (), passphrase, os.environ)
    return {
        "updated": sorted(values),
        "backup": result["backup"],
        "restart_required": any(name.startswith("CLERK_") for name in values),
    }


def _first_value(names: Iterable[str], values: Mapping[str, Any]) -> str:
    for name in names:
        value = values.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def provider_env_payload(
    env_path: Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[dict]:
    """Collect provider slots, preferring process values over the env file."""
    process = os.environ if environ is None else environ
    file_values = _env_values(Path(env_path))
    items = []
    for slot, key_names in PROVIDER_KEY_ENV.items():
        api_key = _first_value(key_names, process) or _first_value(key_names, file_values)
        if not api_key:
            continue
        base_name = PROVIDER_BASE_URL_ENV.get(slot, "")
        base_url = (
            _first_value((base_name,), process)
            or _first_value((base_name,), file_values)
            or None
        )
        items.append({"provider": slot, "api_key": api_key, "base_url": base_url})
    if not items:
        raise CredentialExchangeError("no provider keys are configured")
    return validate_provider_items(items, PROVIDER_KEY_ENV)


def _publish_credential_package(
    env_path: Path, output_path: Path, package: dict, *, force: bool,
) -> None:
    env_path, output_path = Path(env_path), Path(output_path)
    if env_path.resolve() == output_path.resolve():
        raise CredentialExchangeError("output file must differ from the env file")
    if output_path.exists() and not force:
        raise CredentialExchangeError("output file exists; use --force to overwrite")
    encoded = json.dumps(package, indent=2, sort_keys=True) + "\n"
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(
            prefix=".credential-export-", dir=output_path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        if force:
            os.replace(temporary, output_path)
            temporary = None
        else:
            # An atomic hard-link publish closes the check/write overwrite race.
            os.link(temporary, output_path)
            os.unlink(temporary)
            temporary = None
        try:
            os.chmod(output_path, 0o600)
        except OSError:
            pass
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def export_provider_credentials(
    env_path: Path,
    output_path: Path,
    passphrase: str,
    *,
    force: bool = False,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Encrypt provider env values into a package without logging plaintext."""
    items = provider_env_payload(Path(env_path), environ=environ)
    package = encrypt_package("provider_keys", items, passphrase)
    _publish_credential_package(Path(env_path), Path(output_path), package, force=force)
    return {"providers": [item["provider"] for item in items],
            "output": Path(output_path).name,
            "base_urls": {item["provider"]: item["base_url"]
                          for item in items if item["base_url"]}}


def export_provider_credentials_plain(
    env_path: Path,
    output_path: Path,
    *,
    force: bool = False,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Write explicitly requested plaintext provider JSON with no terminal secrets."""
    items = provider_env_payload(Path(env_path), environ=environ)
    package = {
        "schema": PLAIN_SCHEMA,
        "kind": "provider_keys",
        "encryption": "none",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": items,
    }
    _publish_credential_package(Path(env_path), Path(output_path), package, force=force)
    return {"providers": [item["provider"] for item in items],
            "output": Path(output_path).name,
            "base_urls": {item["provider"]: item["base_url"]
                          for item in items if item["base_url"]}}


def validate_plain_provider_package(package: Any) -> list[dict]:
    """Validate the explicit plaintext schema before any environment mutation."""
    if (not isinstance(package, dict)
            or package.get("schema") != PLAIN_SCHEMA
            or package.get("kind") != "provider_keys"
            or package.get("encryption") != "none"):
        raise CredentialExchangeError("unexpected plaintext credential package type")
    return validate_provider_items(package.get("items"), PROVIDER_KEY_ENV)


def apply_provider_payload(
    payload: Any,
    env_path: Path,
    passphrase: str,
    *,
    mode: str = "merge",
    environ: MutableMapping[str, str] | None = None,
    parent_environ: Mapping[str, str] | None = None,
) -> dict:
    """Validate and atomically apply provider items to an env file and process."""
    if mode not in {"merge", "replace"}:
        raise CredentialExchangeError("mode must be merge or replace")
    items = validate_provider_items(payload, PROVIDER_KEY_ENV)
    process = os.environ if environ is None else environ
    parent = dict(process if parent_environ is None else parent_environ)
    listed = {item["provider"] for item in items}
    updates: dict[str, str] = {}
    removals: set[str] = set()

    for item in items:
        slot = item["provider"]
        key_names = PROVIDER_KEY_ENV[slot]
        removals.update(key_names)
        updates[key_names[0]] = item["api_key"]
        base_name = PROVIDER_BASE_URL_ENV.get(slot)
        if base_name:
            removals.add(base_name)
            if item["base_url"]:
                updates[base_name] = item["base_url"]

    if mode == "replace":
        for slot, key_names in PROVIDER_KEY_ENV.items():
            if slot not in listed:
                removals.update(key_names)
                base_name = PROVIDER_BASE_URL_ENV.get(slot)
                if base_name:
                    removals.add(base_name)

    existed_before = set(_env_values(Path(env_path))) | set(process)
    result = _atomic_env_update(
        Path(env_path), updates, removals, passphrase, process)
    managed_names = set(PROVIDER_BASE_URL_ENV.values())
    for names in PROVIDER_KEY_ENV.values():
        managed_names.update(names)
    override_warnings = sorted(
        name for name in managed_names
        if name in parent and parent[name] != process.get(name)
    )
    return {
        "mode": mode,
        "providers": sorted(listed),
        "updated": sorted(updates),
        "removed": sorted((removals - set(updates)) & existed_before),
        "backup": result["backup"],
        "override_warnings": override_warnings,
        "base_urls": {item["provider"]: item["base_url"]
                      for item in items if item["base_url"]},
    }


def import_provider_credentials(
    package: Any,
    env_path: Path,
    passphrase: str,
    *,
    mode: str = "merge",
    environ: MutableMapping[str, str] | None = None,
    parent_environ: Mapping[str, str] | None = None,
) -> dict:
    """Authenticate, validate, then atomically import a provider package."""
    payload = decrypt_package(package, passphrase, "provider_keys")
    return apply_provider_payload(
        payload, env_path, passphrase, mode=mode, environ=environ,
        parent_environ=parent_environ)


def read_env_backup(backup_path: Path, passphrase: str) -> dict:
    """Decrypt and validate a full .env backup without exposing its values."""
    package = json.loads(Path(backup_path).read_text(encoding="utf-8"))
    values = decrypt_package(package, passphrase, "pre_import_backup")
    if not isinstance(values, dict) or not 1 <= len(values) <= 1000:
        raise CredentialExchangeError("invalid environment backup")
    for name, value in values.items():
        if not isinstance(name, str) or not name.isidentifier():
            raise CredentialExchangeError("invalid environment variable name in backup")
        if not isinstance(value, str):
            raise CredentialExchangeError("invalid environment variable value in backup")
    return values


def restore_env_backup(backup_path: Path, env_path: Path, passphrase: str) -> dict:
    """Restore a full .env backup atomically and back up the current file first."""
    values = read_env_backup(backup_path, passphrase)
    env_path = Path(env_path)
    env_path.parent.mkdir(parents=True, exist_ok=True)
    current = _env_values(env_path)
    safety_path = _backup_path(env_path, "pre-restore")
    _write_encrypted_backup(safety_path, current, passphrase)

    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".credential-restore-", dir=env_path.parent)
        os.close(fd)
        for name, value in values.items():
            set_key(temporary, name, value, quote_mode="always")
        applied = _env_values(Path(temporary))
        if applied != values:
            raise CredentialExchangeError("environment restore verification failed")
        os.replace(temporary, env_path)
        temporary = None
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return {"restored": sorted(values), "backup": safety_path.name}
