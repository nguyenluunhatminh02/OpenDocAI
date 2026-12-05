"""Tests for TLS settings, dev-cert generation, and build_ssl_kwargs."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from opendoc_ai.api.tls import build_ssl_kwargs
from opendoc_ai.config import Settings

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def _load_gen_dev_certs():
    """Import scripts/gen_dev_certs.py without requiring scripts/ to be a package."""
    path = _SCRIPTS_DIR / "gen_dev_certs.py"
    spec = importlib.util.spec_from_file_location("gen_dev_certs", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_dev_certs"] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Settings: OPENDOC_TLS_CERTFILE / OPENDOC_TLS_KEYFILE
# ---------------------------------------------------------------------------


def test_settings_tls_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.tls_certfile is None
    assert s.tls_keyfile is None


def test_settings_tls_env_read(monkeypatch) -> None:
    monkeypatch.setenv("OPENDOC_TLS_CERTFILE", "/etc/ssl/dev.crt")
    monkeypatch.setenv("OPENDOC_TLS_KEYFILE", "/etc/ssl/dev.key")
    s = Settings(_env_file=None)
    assert s.tls_certfile == "/etc/ssl/dev.crt"
    assert s.tls_keyfile == "/etc/ssl/dev.key"


# ---------------------------------------------------------------------------
# build_ssl_kwargs
# ---------------------------------------------------------------------------


def test_build_ssl_kwargs_unset() -> None:
    s = Settings(_env_file=None)
    assert build_ssl_kwargs(s) == {}


def test_build_ssl_kwargs_partial_returns_empty() -> None:
    # Only cert set -> no TLS.
    s = Settings(_env_file=None, tls_certfile="/tmp/cert.pem", tls_keyfile=None)
    assert build_ssl_kwargs(s) == {}

    s2 = Settings(_env_file=None, tls_certfile=None, tls_keyfile="/tmp/key.pem")
    assert build_ssl_kwargs(s2) == {}


def test_build_ssl_kwargs_both_set() -> None:
    s = Settings(_env_file=None, tls_certfile="/tmp/cert.pem", tls_keyfile="/tmp/key.pem")
    kwargs = build_ssl_kwargs(s)
    assert kwargs == {"ssl_certfile": "/tmp/cert.pem", "ssl_keyfile": "/tmp/key.pem"}


def test_build_ssl_kwargs_from_env(monkeypatch, tmp_path) -> None:
    cert = tmp_path / "dev.crt"
    key = tmp_path / "dev.key"
    monkeypatch.setenv("OPENDOC_TLS_CERTFILE", str(cert))
    monkeypatch.setenv("OPENDOC_TLS_KEYFILE", str(key))
    s = Settings(_env_file=None)
    assert build_ssl_kwargs(s) == {
        "ssl_certfile": str(cert),
        "ssl_keyfile": str(key),
    }


# ---------------------------------------------------------------------------
# scripts/gen_dev_certs.py — self-signed cert generation
# ---------------------------------------------------------------------------

try:
    import cryptography  # noqa: F401

    HAS_CRYPTOGRAPHY = True
except ImportError:
    HAS_CRYPTOGRAPHY = False


@pytest.mark.skipif(not HAS_CRYPTOGRAPHY, reason="cryptography not installed")
def test_gen_dev_certs_generates_matching_pair(tmp_path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    mod = _load_gen_dev_certs()
    cert_path, key_path = mod.generate(tmp_path, common_name="localhost")

    assert cert_path.exists()
    assert key_path.exists()
    assert cert_path.name == "dev.crt"
    assert key_path.name == "dev.key"

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)

    # Key must match the certificate's public key.
    assert isinstance(key, rsa.RSAPrivateKey)
    assert key.public_key().public_numbers() == cert.public_key().public_numbers()

    # Self-signed: subject == issuer.
    assert cert.subject == cert.issuer


@pytest.mark.skipif(not HAS_CRYPTOGRAPHY, reason="cryptography not installed")
def test_gen_dev_certs_main_writes_files(tmp_path) -> None:
    mod = _load_gen_dev_certs()
    rc = mod.main(["--out-dir", str(tmp_path), "--cn", "localhost"])
    assert rc == 0
    assert (tmp_path / "dev.crt").exists()
    assert (tmp_path / "dev.key").exists()
