"""Object store factory — returns the right store for the current config.

- Default: ``LocalObjectStore(data_dir / "objects")``.
- If ``OPENDOC_S3_ENDPOINT`` + bucket are set: ``S3ObjectStore`` (boto3-guarded).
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

    # S3 path (optional; boto3-guarded inside the class).
    if settings.s3_endpoint and settings.s3_bucket:
        try:
            from opendoc_ai.storage.s3 import S3ObjectStore

            inner = S3ObjectStore(
                endpoint=settings.s3_endpoint,
                bucket=settings.s3_bucket,
                access_key=settings.s3_access_key or "",
                secret_key=settings.s3_secret_key or "",
            )
        except Exception:
            # Fall back to local if S3 construction fails (e.g. boto3 missing).
            inner = LocalObjectStore(settings.data_dir / "objects")
    else:
        inner = LocalObjectStore(settings.data_dir / "objects")

    # Wrap with encryption if a key is configured.
    if settings.encryption_key:
        from opendoc_ai.storage.encrypted import EncryptedObjectStore

        return EncryptedObjectStore(inner, settings.encryption_key)

    return inner
