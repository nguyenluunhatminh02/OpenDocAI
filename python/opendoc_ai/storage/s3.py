"""S3-compatible object store (Master Plan §9.2).

Mirrors :class:`opendoc_ai.storage.local.LocalObjectStore` exactly at the
protocol level: ``put/get/exists/delete/read_text/put_text``. ``boto3`` is an
optional dependency, so importing this module must never require it.

Design notes
------------
- ``_BOTO3_AVAILABLE`` is resolved once at import time via a guarded import.
- Constructing without a client raises a clear ``RuntimeError`` when boto3 is
  missing; constructing with an injected ``client`` always works (useful for
  tests and for reusing a shared client).
- :attr:`S3ObjectStore.available` is ``False`` whenever boto3 is missing,
  regardless of an injected client.
- Keys are validated with the same rules as ``LocalObjectStore`` (no absolute
  keys, no ``..`` traversal segments) *before* any client call, so traversal is
  rejected even when boto3 is absent.
"""

from __future__ import annotations

from typing import Any, Protocol

try:  # Optional dependency: keep the module importable without boto3.
    import boto3  # type: ignore
except ImportError:  # pragma: no cover - exercised on environments without boto3
    boto3 = None  # type: ignore[assignment]

_BOTO3_AVAILABLE: bool = boto3 is not None

_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound", "NoSuchBucket"})


def validate_object_key(key: str) -> str:
    """Validate an S3 object key, returning it unchanged when safe.

    Rules intentionally match ``LocalObjectStore._path``: reject absolute paths
    and any ``..`` segment that could escape the storage root. An empty key is
    rejected as well because S3 keys must be non-empty here.
    """

    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"invalid object key: {key!r}")
    if "\x00" in key:
        raise ValueError(f"invalid object key (NUL byte): {key!r}")

    # Treat backslashes like separators so Windows-style traversal is caught on
    # every platform (an S3 key is opaque, but the safety rule is the same).
    normalized = key.replace("\\", "/")

    # Absolute paths: POSIX, UNC, and Windows drive-letter forms.
    if normalized.startswith("/") or (
        len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha()
    ):
        raise ValueError(f"invalid object key (absolute): {key!r}")

    if any(segment == ".." for segment in normalized.split("/")):
        raise ValueError(f"invalid object key (path traversal): {key!r}")

    return key


class _S3Client(Protocol):  # Structural hint only; boto3 clients satisfy it.
    def put_object(self, **kwargs: Any) -> Any: ...
    def get_object(self, **kwargs: Any) -> Any: ...
    def head_object(self, **kwargs: Any) -> Any: ...
    def delete_object(self, **kwargs: Any) -> Any: ...


class S3ObjectStore:
    """Object store backed by any S3-compatible endpoint (AWS, MinIO, R2)."""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        region_name: str | None = None,
        client: _S3Client | None = None,
    ) -> None:
        if not bucket:
            raise ValueError("bucket must be a non-empty string")

        self.bucket = bucket

        if client is not None:
            self._client: _S3Client | None = client
            return

        if not _BOTO3_AVAILABLE:
            raise RuntimeError(
                "S3ObjectStore requires the optional 'boto3' dependency, which is "
                "not installed. Install boto3 or inject a pre-built client."
            )

        self._client = boto3.client(  # type: ignore[union-attr]
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region_name,
        )

    @property
    def available(self) -> bool:
        """True only when boto3 is installed and a client is present."""

        return bool(_BOTO3_AVAILABLE and self._client is not None)

    @classmethod
    def from_settings(cls, settings: Any, *, client: _S3Client | None = None) -> "S3ObjectStore":
        """Build a store from :class:`opendoc_ai.config.Settings`.

        Raises ``ValueError`` when no ``s3_bucket`` is configured.
        """

        bucket = getattr(settings, "s3_bucket", None)
        if not bucket:
            raise ValueError("settings.s3_bucket must be set to use S3ObjectStore")
        return cls(
            bucket,
            endpoint_url=getattr(settings, "s3_endpoint", None),
            access_key=getattr(settings, "s3_access_key", None),
            secret_key=getattr(settings, "s3_secret_key", None),
            client=client,
        )

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def validate_key(key: str) -> str:
        """Public alias for :func:`validate_object_key`."""

        return validate_object_key(key)

    def _client_or_raise(self) -> _S3Client:
        if self._client is None:  # Defensive: constructor guarantees otherwise.
            raise RuntimeError("S3ObjectStore has no client configured")
        return self._client

    @staticmethod
    def _is_not_found(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if not isinstance(response, dict):
            return False
        code = response.get("Error", {}).get("Code")
        return code in _NOT_FOUND_CODES

    # ------------------------------------------------------------------ #
    # ObjectStore protocol
    # ------------------------------------------------------------------ #
    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        self.validate_key(key)
        self._client_or_raise().put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )
        return key

    def get(self, key: str) -> bytes:
        self.validate_key(key)
        response = self._client_or_raise().get_object(Bucket=self.bucket, Key=key)
        body = response["Body"]
        return body.read()

    def exists(self, key: str) -> bool:
        self.validate_key(key)
        try:
            self._client_or_raise().head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception as exc:  # noqa: BLE001 - narrow via response code below
            if self._is_not_found(exc):
                return False
            raise

    def delete(self, key: str) -> None:
        self.validate_key(key)
        # S3 deletes are idempotent: deleting a missing key is a no-op.
        self._client_or_raise().delete_object(Bucket=self.bucket, Key=key)

    def read_text(self, key: str, encoding: str = "utf-8") -> str:
        return self.get(key).decode(encoding)

    def put_text(
        self, key: str, text: str, *, content_type: str = "text/plain; charset=utf-8"
    ) -> str:
        return self.put(key, text.encode("utf-8"), content_type=content_type)
