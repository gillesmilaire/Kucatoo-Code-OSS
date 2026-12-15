"""Self-signed certificate generation for local HTTPS development."""

from __future__ import annotations

import ipaddress
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


class CertificateError(ValueError):
    """Safe, user-facing certificate generation error."""


def _host_name(value: Any) -> str:
    host = str(value or "").strip().rstrip(".").lower()
    if not host or len(host) > 253 or any(ord(char) < 33 for char in host):
        raise CertificateError("host must be a valid DNS name or IP address")
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    labels = host.split(".")
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
           for label in labels):
        raise CertificateError("host must be a valid DNS name or IP address")
    return host


def _san_entries(host: str) -> tuple[list[str], list[x509.GeneralName]]:
    names = []
    for candidate in ("localhost", "127.0.0.1", "::1", host):
        candidate = _host_name(candidate)
        if candidate not in names:
            names.append(candidate)
    entries = []
    for name in names:
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            entries.append(x509.DNSName(name))
    return names, entries


def _publish(temp: Path, target: Path, *, force: bool) -> None:
    if force:
        os.replace(temp, target)
    else:
        os.link(temp, target)
        temp.unlink()


def generate_self_signed_certificate(
    workspace: str | os.PathLike,
    *,
    host: str = "localhost",
    days: int = 30,
    force: bool = False,
) -> dict[str, Any]:
    """Generate a local certificate and private key without printing secrets."""
    host = _host_name(host)
    if type(days) is not int or not 1 <= days <= 3650:
        raise CertificateError("certificate validity must be between 1 and 3650 days")
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise CertificateError("workspace must be an existing directory")
    names, san_entries = _san_entries(host)
    slug = re.sub(r"[^a-z0-9.-]+", "-", host).strip("-.") or "localhost"
    directory = root / "certs"
    directory.mkdir(parents=True, exist_ok=True)
    certificate_path = directory / f"{slug}.crt"
    key_path = directory / f"{slug}.key"
    if not force and (certificate_path.exists() or key_path.exists()):
        raise CertificateError(
            "certificate or key already exists; use --force to regenerate")

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=days)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, host),
    ])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(expires)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )
    key_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    certificate_bytes = certificate.public_bytes(serialization.Encoding.PEM)

    temporary = []
    created = []
    try:
        for content in (key_bytes, certificate_bytes):
            fd, name = tempfile.mkstemp(prefix=".certificate-", dir=directory)
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            temporary.append(Path(name))
        try:
            os.chmod(temporary[0], 0o600)
        except OSError:
            pass
        _publish(temporary[0], key_path, force=force)
        created.append(key_path)
        temporary.pop(0)
        _publish(temporary[0], certificate_path, force=force)
        created.append(certificate_path)
        temporary.pop(0)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    except Exception as exc:
        for path in temporary:
            path.unlink(missing_ok=True)
        # A no-force failure must not leave a newly created mismatched pair.
        if not force:
            for path in created:
                path.unlink(missing_ok=True)
        if isinstance(exc, CertificateError):
            raise
        raise CertificateError("could not write certificate pair") from exc

    return {
        "certificate": str(certificate_path),
        "key": str(key_path),
        "hosts": names,
        "expires_at": expires.isoformat(timespec="seconds"),
    }
