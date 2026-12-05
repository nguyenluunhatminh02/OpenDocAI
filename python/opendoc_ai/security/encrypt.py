"""At-rest encryption helpers (Master Plan §17.6).

AES-256-GCM with a versioned binary header. The ``cryptography`` package is an
optional dependency: this module always imports, but any operation that needs
crypto raises a clear :class:`UnavailableError` when the library is absent.

Blob layout (version 1)::

    offset  size  field
    0       4     magic b"ODAI"
    4       1     format version (0x01)
    5       12    nonce (AES-GCM standard size)
    17      ...   ciphertext || 16-byte GCM tag

The magic+version bytes are fed to AES-GCM as associated data so a future
version bump cannot silently reinterpret an old blob under the wrong header.

API
---
- ``encrypt_bytes(data, key_b64) -> bytes``
- ``decrypt_bytes(blob, key_b64) -> bytes``
- ``derive_key(passphrase, salt) -> str`` (base64-encoded AES-256 key)

Keys are base64-encoded 32-byte values (AES-256). Derive them from a
passphrase with :func:`derive_key` (Scrypt) or generate with
``os.urandom(32)`` + base64.
"""

from __future__ import annotations

import base64
import os
from typing import Final

try:  # Optional dependency — never fail at import time.
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    _CRYPTOGRAPHY_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only when cryptography is absent
    InvalidTag = None  # type: ignore[assignment]
    AESGCM = None  # type: ignore[assignment]
    Scrypt = None  # type: ignore[assignment]
    _CRYPTOGRAPHY_AVAILABLE = False

__all__ = [
    "UnavailableError",
    "EncryptionError",
    "encrypt_bytes",
    "decrypt_bytes",
    "derive_key",
    "HAS_CRYPTOGRAPHY",
]

_MAGIC: Final[bytes] = b"ODAI"
_VERSION_V1: Final[int] = 1
_NONCE_SIZE: Final[int] = 12
_TAG_SIZE: Final[int] = 16
_KEY_SIZE: Final[int] = 32
_HEADER_SIZE: Final[int] = len(_MAGIC) + 1 + _NONCE_SIZE  # 17
# Scrypt parameters: interactive cost, ~10–50 ms on a modern CPU.
_SCRYPT_N: Final[int] = 2**14
_SCRYPT_R: Final[int] = 8
_SCRYPT_P: Final[int] = 1
_MIN_SALT_SIZE: Final[int] = 8

HAS_CRYPTOGRAPHY: Final[bool] = _CRYPTOGRAPHY_AVAILABLE


class UnavailableError(RuntimeError):
    """An optional dependency required for this operation is not installed."""


class EncryptionError(Exception):
    """Ciphertext could not be decrypted (wrong key, tampered or malformed data)."""


def _require_crypto() -> None:
    """Raise :class:`UnavailableError` when ``cryptography`` is missing."""
    if not _CRYPTOGRAPHY_AVAILABLE:
        raise UnavailableError(
            "cryptography is required for at-rest encryption; "
            "install it with 'pip install cryptography'."
        )


def _load_key(key_b64: str) -> bytes:
    """Decode a base64 AES-256 key; raise ``ValueError`` on bad input."""
    if not isinstance(key_b64, str) or not key_b64:
        raise ValueError("INVALID_KEY: expected a non-empty base64 key string")
    try:
        key = base64.b64decode(key_b64, validate=True)
    except (ValueError, TypeError) as exc:  # binascii.Error subclasses ValueError
        raise ValueError("INVALID_KEY: key is not valid base64") from exc
    if len(key) != _KEY_SIZE:
        raise ValueError(
            f"INVALID_KEY_LENGTH: expected {_KEY_SIZE} bytes (AES-256), got {len(key)}"
        )
    return key


def encrypt_bytes(data: bytes, key_b64: str) -> bytes:
    """Encrypt ``data`` with AES-256-GCM under ``key_b64``.

    Returns a versioned blob: magic + version byte + 12-byte nonce +
    ciphertext (GCM tag appended by the cipher).

    Raises
    ------
    UnavailableError
        When the optional ``cryptography`` package is not installed.
    ValueError
        When ``data`` is not bytes-like or ``key_b64`` is not a 32-byte
        base64-encoded key.
    """
    _require_crypto()
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise TypeError(f"INVALID_DATA: expected bytes, got {type(data).__name__}")
    key = _load_key(key_b64)
    header = _MAGIC + bytes([_VERSION_V1])
    nonce = os.urandom(_NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(nonce, data, header)
    return header + nonce + ciphertext


def decrypt_bytes(blob: bytes, key_b64: str) -> bytes:
    """Decrypt a blob produced by :func:`encrypt_bytes`.

    Raises
    ------
    UnavailableError
        When the optional ``cryptography`` package is not installed.
    EncryptionError
        When the blob is malformed, uses an unsupported format version, or
        fails authentication (wrong key or tampered ciphertext).
    ValueError
        When ``key_b64`` is not a 32-byte base64-encoded key.
    """
    _require_crypto()
    if isinstance(blob, (bytearray, memoryview)):
        blob = bytes(blob)
    if not isinstance(blob, bytes):
        raise TypeError(f"INVALID_BLOB: expected bytes, got {type(key_b64).__name__}")
    key = _load_key(key_b64)

    min_len = _HEADER_SIZE + _TAG_SIZE
    if len(blob) < min_len:
        raise EncryptionError(
            f"INVALID_BLOB: ciphertext too short ({len(blob)} < {min_len} bytes)"
        )
    if blob[: len(_MAGIC)] != _MAGIC:
        raise EncryptionError("INVALID_HEADER: blob does not start with ODAI magic")
    version = blob[len(_MAGIC)]
    if version != _VERSION_V1:
        raise EncryptionError(
            f"UNSUPPORTED_VERSION: format version {version} is not supported "
            f"(expected {_VERSION_V1})"
        )

    header = blob[: len(_MAGIC) + 1]
    nonce = blob[len(_MAGIC) + 1 : _HEADER_SIZE]
    ciphertext = blob[_HEADER_SIZE:]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, header)
    except InvalidTag as exc:
        raise EncryptionError(
            "DECRYPT_FAILED: wrong key or tampered ciphertext"
        ) from exc


def derive_key(passphrase: str, salt: bytes) -> str:
    """Derive a base64-encoded AES-256 key from ``passphrase`` and ``salt``.

    Uses Scrypt (n=2**14, r=8, p=1). Same passphrase + salt always yields the
    same key; store the salt alongside encrypted data if you need to re-derive.

    Raises
    ------
    UnavailableError
        When the optional ``cryptography`` package is not installed.
    ValueError
        When ``passphrase`` is empty or ``salt`` is shorter than 8 bytes.
    TypeError
        When ``salt`` is not bytes-like.
    """
    _require_crypto()
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("EMPTY_PASSPHRASE: passphrase must be a non-empty string")
    if isinstance(salt, (bytearray, memoryview)):
        salt = bytes(salt)
    if not isinstance(salt, bytes):
        raise TypeError(f"INVALID_SALT: expected bytes, got {type(salt).__name__}")
    if len(salt) < _MIN_SALT_SIZE:
        raise ValueError(
            f"SHORT_SALT: salt must be at least {_MIN_SALT_SIZE} bytes, got {len(salt)}"
        )
    kdf = Scrypt(salt=salt, length=_KEY_SIZE, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    key = kdf.derive(passphrase.encode("utf-8"))
    return base64.b64encode(key).decode("ascii")
