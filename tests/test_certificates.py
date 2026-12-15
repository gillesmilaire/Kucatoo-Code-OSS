"""Offline tests for local HTTPS certificate generation."""

from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from model_harness import certificates


def test_default_certificate_has_matching_key_and_loopback_sans(tmp_path, capsys):
    result = certificates.generate_self_signed_certificate(tmp_path)
    certificate_path = Path(result["certificate"])
    key_path = Path(result["key"])
    assert certificate_path == tmp_path / "certs" / "localhost.crt"
    assert key_path == tmp_path / "certs" / "localhost.key"

    certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
    key = load_pem_private_key(key_path.read_bytes(), password=None)
    assert certificate.public_key().public_numbers() == key.public_key().public_numbers()
    assert key.key_size == 2048
    san = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["localhost"]
    assert set(san.get_values_for_type(x509.IPAddress)) == {
        ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}
    assert datetime.fromisoformat(result["expires_at"]) > datetime.now(timezone.utc)
    assert "PRIVATE KEY" not in capsys.readouterr().out


def test_certificate_collision_and_explicit_force_regeneration(tmp_path):
    first = certificates.generate_self_signed_certificate(tmp_path)
    cert_before = Path(first["certificate"]).read_bytes()
    key_before = Path(first["key"]).read_bytes()

    with pytest.raises(certificates.CertificateError, match="--force"):
        certificates.generate_self_signed_certificate(tmp_path)
    assert Path(first["certificate"]).read_bytes() == cert_before
    assert Path(first["key"]).read_bytes() == key_before

    second = certificates.generate_self_signed_certificate(tmp_path, force=True)
    assert Path(second["certificate"]).read_bytes() != cert_before
    assert Path(second["key"]).read_bytes() != key_before


def test_custom_dns_and_ip_hosts_have_correct_sans(tmp_path):
    dns = certificates.generate_self_signed_certificate(
        tmp_path, host="App.Example.Test", days=1)
    certificate = x509.load_pem_x509_certificate(
        Path(dns["certificate"]).read_bytes())
    san = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == [
        "localhost", "app.example.test"]

    ip_result = certificates.generate_self_signed_certificate(
        tmp_path, host="192.0.2.10", force=False)
    ip_cert = x509.load_pem_x509_certificate(
        Path(ip_result["certificate"]).read_bytes())
    ip_san = ip_cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("192.0.2.10") in ip_san.get_values_for_type(
        x509.IPAddress)


def test_invalid_host_days_and_workspace_are_rejected(tmp_path):
    for host in ("https://bad.example", "bad host", "bad_host"):
        with pytest.raises(certificates.CertificateError):
            certificates.generate_self_signed_certificate(tmp_path, host=host)
    for days in (0, -1, 3651, True):
        with pytest.raises(certificates.CertificateError):
            certificates.generate_self_signed_certificate(tmp_path, days=days)
    with pytest.raises(certificates.CertificateError, match="workspace"):
        certificates.generate_self_signed_certificate(tmp_path / "missing")
