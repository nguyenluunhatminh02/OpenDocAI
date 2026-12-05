"""Encryption wrapper for any ObjectStore (Master Plan §17.6).

Wraps an underlying store so that every ``put`` encrypts bytes with AES-256-GCM
and every ``get`` decrypts them. The wrapper is transparent to callers: the
``ObjectStore`` protocol is preserved. Encryption is opt-in via the
``OPENDOC_ENCRYPTION_KEY`` setting (base64-encoded 32-byte AES key).

Blob format (see ``security/encrypt.py``):
    magic b"ODAI" (4) + version byte (1) + nonce (12) + ciphertext + tag (16)

Backward compatibility:
- When ``encryption_key`` is set, ``put`` always writes encrypted blobs.
- ``get`` auto-detects: if the blob starts with the ODAI magic, decrypt it;
  otherwise return raw bytes (allows reading legacy unencrypted objects during
  migration). This is safe because the magic is 4 specific bytes that will not
  collide with typical content (PDF starts with %PDF-, JSON with {, PNG with
  \x89PNG, etc.).
- ``exists``/``delete``/``read_text``/``put_text`` delegate unchanged (metadata
  operations do not need decryption).

When ``cryptography`` is not installed, the wrapper raises
``UnavailableError`` on first encrypt/decrypt call. Construction itself always
succeeds so the app can boot and report the missing dependency clearly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opendoc_ai.security.encrypt import (
    HAS_CRYPTOGRAPHY,
    UnavailableError,
    decrypt_bytes,
    encrypt_bytes,
)

if TYPE_CHECKING:
    from opendoc_ai.storage.base import ObjectStore

_MAGIC = b"ODAI"


class EncryptedObjectStore:
    """Transparent encryption wrapper around any ObjectStore.

    Constructor never fails; encryption errors surface on first use.
    """

    def __init__(self, inner: "ObjectStore", key_b64: str) -> None:
        if not key_b64:
            raise ValueError("encryption key must be a non-empty base64 string")
        self._inner = inner
        self._key = key_b64
        if not HAS_CRYPTOGRAPHY:
            # Defer the error to first use so the app can still boot and
            # surface the missing dependency via a clear message.
            self._unavailable_reason = (
                "cryptography package is not installed; "
                "install with 'pip install cryptography' to enable at-rest encryption"
            )
        else:
            self._unavailable_reason = None

    def _require_crypto(self) -> None:
        if self._unavailable_reason:
            raise UnavailableError(self._unavailable_reason)

    @staticmethod
    def _is_encrypted(blob: bytes) -> bool:
        return len(blob) >= len(_MAGIC) and blob[: len(_MAGIC)] == _MAGIC

    # --- ObjectStore protocol -------------------------------------------------

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        self._require_crypto()
        encrypted = encrypt_bytes(data, self._key)
        return self._inner.put(key, encrypted, content_type=content_type)

    def get(self, key: str) -> bytes:
        blob = self._inner.get(key)
        if self._is_encrypted(blob):
            self._require_crypto()
            return decrypt_bytes(blob, self._key)
        # Legacy unencrypted blob — return as-is (migration-friendly).
        return blob

    def exists(self, key: str) -> bool:
        return self._inner.exists(key)

    def delete(self, key: str) -> None:
        self._inner.delete(key)

    def read_text(self, key: str, encoding: str = "utf-8") -> str:
        return self.get(key).decode(encoding)

    def put_text(self, key: str, text: str, *, content_type: str = "text/plain; charset=utf-8") -> str:
        return self.put(key, text.encode("utf-8"), content_type=content_type)

    # --- Introspection --------------------------------------------------------

    @property
    def inner(self) -> "ObjectStore":
        return self._inner

    @property
    def root(self):
        """Expose underlying root for tests/tools that need filesystem access."""
        return getattr(self._inner, "root", None)
