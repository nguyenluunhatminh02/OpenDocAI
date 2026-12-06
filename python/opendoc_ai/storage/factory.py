"""Object store factory — returns the right store for the current config.

- Default: ``LocalObjectStore(data_dir / "objects")``.
- If ``OPENDOC_S3_ENDPOINT`` + bucket are set: ``S3ObjectStore``. Construction
  errors (boto3 missing, bad config, ...) propagate — fail fast instead of
  silently writing to container-local disk.
- If ``OPENDOC_ENCRYPTION_KEY`` is set: wrap whichever store in
  ``EncryptedObjectStore`` for transparent at-rest encryption.

Callers should use :func:`get_store` rather than constructing stores directly,
so the encryption wrapper is applied consistently across api/worker/CLI.
"""

from __future__ import annotations

from opendoc_ai.config import get_settings
from opendoc_ai.storage.local import LocalObjectStore


def get_store():
    """Return the configured object store, wrapped with encryption if enabled."""
    settings = get_settings()

    # S3 path (optional; both endpoint and bucket must be set).
    # Construction errors propagate: if the operator configured S3, failing to
    # build the store must crash rather than silently fall back to local disk.
    if settings.s3_endpoint and settings.s3_bucket:
        from opendoc_ai.storage.s3 import S3ObjectStore

        inner = S3ObjectStore(
            endpoint_url=settings.s3_endpoint,
            bucket=settings.s3_bucket,
            access_key=settings.s3_access_key or "",
            secret_key=settings.s3_secret_key or "",
        )
    else:
        inner = LocalObjectStore(settings.data_dir / "objects")

    # Wrap with encryption if a key is configured.
    if settings.encryption_key:
        from opendoc_ai.storage.encrypted import EncryptedObjectStore

        return EncryptedObjectStore(inner, settings.encryption_key)

    return inner
