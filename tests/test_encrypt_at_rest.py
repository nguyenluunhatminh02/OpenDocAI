"""Tests for at-rest encryption (Master Plan §17.6).

``cryptography`` is optional: crypto-dependent tests skip when it is not
installed. The UnavailableError guard test runs regardless (it monkeypatches
the module flag).
"""

from __future__ import annotations

import base64
import os

import pytest

from opendoc_ai.security import encrypt as encrypt_mod
from opendoc_ai.security.encrypt import (
    EncryptionError,
    UnavailableError,
    decrypt_bytes,
    derive_key,
    encrypt_bytes,
)

HAS_CRYPTOGRAPHY = encrypt_mod._CRYPTOGRAPHY_AVAILABLE
_NEEDS_CRYPTO = pytest.mark.skipif(
    not HAS_CRYPTOGRAPHY,
    reason="cryptography is not installed; at-rest encryption unavailable",
)


def _key_b64(seed: bytes | None = None) -> str:
    """Return a base64 AES-256 key (fresh random unless ``seed`` given)."""
    raw = seed if seed is not None else os.urandom(32)
    assert len(raw) == 32
    return base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------
# UnavailableError guard (always runs)
# ---------------------------------------------------------------------------


def test_unavailable_error_without_cryptography(monkeypatch) -> None:
    """Each public op raises UnavailableError when cryptography is missing."""
    monkeypatch.setattr(encrypt_mod, "_CRYPTOGRAPHY_AVAILABLE", False)
    key = _key_b64()
    with pytest.raises(UnavailableError, match="cryptography"):
        encrypt_bytes(b"payload", key)
    with pytest.raises(UnavailableError, match="cryptography"):
        decrypt_bytes(b"\x00" * 40, key)
    with pytest.raises(UnavailableError, match="cryptography"):
        derive_key("correct horse battery staple", b"0123456789abcdef")


# ---------------------------------------------------------------------------
# Roundtrip
# ---------------------------------------------------------------------------


@_NEEDS_CRYPTO
def test_roundtrip_bytes() -> None:
    key = _key_b64()
    payload = b"%PDF-1.7\n% dummy document body\n"
    blob = encrypt_bytes(payload, key)
    assert isinstance(blob, bytes)
    assert blob != payload
    assert decrypt_bytes(blob, key) == payload


@_NEEDS_CRYPTO
def test_roundtrip_vietnamese_utf8() -> None:
    key = _key_b64()
    text = "Hợp đồng số 01 — đã xử lý. Tài liệu bí mật."
    payload = text.encode("utf-8")
    assert decrypt_bytes(encrypt_bytes(payload, key), key) == payload


@_NEEDS_CRYPTO
def test_roundtrip_empty_payload() -> None:
    key = _key_b64()
    assert decrypt_bytes(encrypt_bytes(b"", key), key) == b""


@_NEEDS_CRYPTO
def test_roundtrip_binary_payload() -> None:
    key = _key_b64()
    payload = bytes(range(256)) * 4
    assert decrypt_bytes(encrypt_bytes(payload, key), key) == payload


@_NEEDS_CRYPTO
def test_header_is_versioned_v1_with_nonce() -> None:
    """Blob starts with ODAI magic, version byte 1, then a 12-byte nonce."""
    key = _key_b64()
    blob = encrypt_bytes(b"data", key)
    assert blob[:4] == b"ODAI"
    assert blob[4] == 1
    assert len(blob) >= 17 + 16  # header + tag
    # Two encryptions of the same plaintext must differ (fresh nonce).
    assert encrypt_bytes(b"data", key) != blob


@_NEEDS_CRYPTO
def test_derive_key_stable_and_usable() -> None:
    salt = b"unit-test-salt-01"
    k1 = derive_key("mật khẩu", salt)
    k2 = derive_key("mật khẩu", salt)
    k3 = derive_key("mật khẩu khác", salt)
    assert k1 == k2
    assert k1 != k3
    # Key must be valid base64 for a 32-byte AES key.
    assert len(base64.b64decode(k1)) == 32
    # And usable for a full encrypt/decrypt roundtrip.
    payload = "Tài liệu mã hóa.".encode("utf-8")
    assert decrypt_bytes(encrypt_bytes(payload, k1), k1) == payload


# ---------------------------------------------------------------------------
# Wrong key / tampered ciphertext
# ---------------------------------------------------------------------------


@_NEEDS_CRYPTO
def test_wrong_key_raises() -> None:
    key_a = _key_b64(seed=b"A" * 32)
    key_b = _key_b64(seed=b"B" * 32)
    blob = encrypt_bytes(b"secret payload", key_a)
    with pytest.raises(EncryptionError, match="wrong key|DECRYPT_FAILED"):
        decrypt_bytes(blob, key_b)


@_NEEDS_CRYPTO
def test_tampered_ciphertext_raises() -> None:
    key = _key_b64()
    blob = bytearray(encrypt_bytes(b"important document bytes", key))
    # Flip one bit in the ciphertext/tag region (past the 17-byte header).
    blob[-1] ^= 0x01
    with pytest.raises(EncryptionError, match="wrong key|DECRYPT_FAILED|tampered"):
        decrypt_bytes(bytes(blob), key)


@_NEEDS_CRYPTO
def test_tampered_nonce_raises() -> None:
    key = _key_b64()
    blob = bytearray(encrypt_bytes(b"payload", key))
    # Nonce lives at offset 5..16 — corrupt it.
    blob[5] ^= 0xFF
    with pytest.raises(EncryptionError):
        decrypt_bytes(bytes(blob), key)


@_NEEDS_CRYPTO
def test_tampered_header_magic_raises() -> None:
    key = _key_b64()
    blob = bytearray(encrypt_bytes(b"payload", key))
    blob[0] = ord("X")
    with pytest.raises(EncryptionError, match="INVALID_HEADER|magic"):
        decrypt_bytes(bytes(blob), key)


@_NEEDS_CRYPTO
def test_unsupported_version_raises() -> None:
    key = _key_b64()
    blob = bytearray(encrypt_bytes(b"payload", key))
    blob[4] = 99
    with pytest.raises(EncryptionError, match="UNSUPPORTED_VERSION|version"):
        decrypt_bytes(bytes(blob), key)


@_NEEDS_CRYPTO
def test_short_blob_raises() -> None:
    key = _key_b64()
    with pytest.raises(EncryptionError, match="too short|INVALID_BLOB"):
        decrypt_bytes(b"ODAI", key)


# ---------------------------------------------------------------------------
# Key validation (independent of crypto availability for the error type)
# ---------------------------------------------------------------------------


def test_invalid_key_length_raises_value_error() -> None:
    short = base64.b64encode(b"tooshort").decode("ascii")
    if HAS_CRYPTOGRAPHY:
        with pytest.raises(ValueError, match="INVALID_KEY_LENGTH"):
            encrypt_bytes(b"data", short)
        with pytest.raises(ValueError, match="INVALID_KEY_LENGTH"):
            decrypt_bytes(b"\x00" * 40, short)
    else:
        with pytest.raises(UnavailableError):
            encrypt_bytes(b"data", short)


def test_non_base64_key_raises_value_error() -> None:
    if HAS_CRYPTOGRAPHY:
        with pytest.raises(ValueError, match="INVALID_KEY"):
            encrypt_bytes(b"data", "!!!not-base64!!!")
    else:
        with pytest.raises(UnavailableError):
            encrypt_bytes(b"data", "!!!not-base64!!!")


@_NEEDS_CRYPTO
def test_derive_key_validation() -> None:
    salt = b"0123456789abcdef"
    with pytest.raises(ValueError, match="EMPTY_PASSPHRASE"):
        derive_key("", salt)
    with pytest.raises(ValueError, match="SHORT_SALT"):
        derive_key("pass", b"short")
    with pytest.raises(TypeError, match="INVALID_SALT"):
        derive_key("pass", "not-bytes")  # type: ignore[arg-type]
