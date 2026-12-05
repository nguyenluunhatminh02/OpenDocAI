"""Presigned upload URL generation (Master Plan §13.2).

Generates upload URLs that clients can PUT bytes to directly. For S3-backed
stores this is a real presigned PUT; for local stores it is an API-relative
URL that routes through the two-step upload endpoint.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from opendoc_ai.storage.quarantine import QUARANTINE_PREFIX


class PresignError(Exception):
    """Raised when a presign operation fails."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def presign_upload(
    store: Any,
    *,
    key: str,
    content_type: str,
    max_bytes: int,
    expires_in: int,
) -> dict:
    """Generate a presigned upload URL for a quarantine key.

    Parameters
    ----------
    store:
        An :class:`~opendoc_ai.storage.base.ObjectStore` implementation.
    key:
        The quarantine object key. Must start with ``quarantine/``.
    content_type:
        The MIME type the client must declare when uploading.
    max_bytes:
        Maximum allowed upload size in bytes.
    expires_in:
        Number of seconds until the URL expires.

    Returns
    -------
    dict
        ``upload_url`` (str), ``method`` (always ``"PUT"``), ``headers``
        (dict the client must send), ``expires_at`` (ISO-8601 timestamp),
        ``max_bytes`` (int, advisory size cap the API enforces).

    Notes
    -----
    - For :class:`~opendoc_ai.storage.local.LocalObjectStore` the returned
      URL is API-relative (e.g. ``/api/v1/uploads/<key>``). The bytes still
      pass through the API process; this is the local-development equivalent
      of a presigned URL.
    - For :class:`~opendoc_ai.storage.s3.S3ObjectStore` a real S3 presigned
      PUT is generated via ``boto3``. Constraints: the URL is bound to the
      bucket, key, content-type and expires after ``expires_in`` seconds.
      The client must send the returned headers verbatim (the signature
      covers ``Content-Type``). ``max_bytes`` is advisory for local stores
      (the API rejects oversized bodies with 413); against real S3 enforce it
      with a bucket policy / ``content-length-range`` or verify size after
      upload during complete-upload validation.
    """

    if not key.startswith(QUARANTINE_PREFIX):
        raise PresignError(
            "INVALID_PREFIX",
            f"Key {key!r} does not start with required prefix {QUARANTINE_PREFIX!r}.",
        )

    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.storage.s3 import S3ObjectStore

    expires_at = time.time() + expires_in

    if isinstance(store, LocalObjectStore):
        return _presign_local(key, content_type, max_bytes, expires_in, expires_at)
    if isinstance(store, S3ObjectStore):
        return _presign_s3(store, key, content_type, max_bytes, expires_in, expires_at)

    raise PresignError(
        "UNSUPPORTED_STORE",
        f"presign_upload does not support store type {type(store).__name__!r}.",
    )


def _presign_local(
    key: str,
    content_type: str,
    max_bytes: int,
    expires_in: int,
    expires_at: float,
) -> dict:
    """Return an API-relative upload URL for local stores."""

    encoded_key = quote(key, safe="/")
    upload_url = f"/api/v1/uploads/{encoded_key}"

    return {
        "upload_url": upload_url,
        "method": "PUT",
        "headers": {
            "Content-Type": content_type,
        },
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        "max_bytes": max_bytes,
    }


def _presign_s3(
    store: Any,
    key: str,
    content_type: str,
    max_bytes: int,
    expires_in: int,
    expires_at: float,
) -> dict:
    """Generate a real S3 presigned PUT URL.

    Constraints
    -----------
    - The URL is bound to the store's bucket and the given key.
    - The client must send ``Content-Type: <content_type>``; the signature
      covers it.
    - The URL expires after ``expires_in`` seconds.
    - Requires ``boto3`` to be installed and the store to have a client.
    - ``max_bytes`` is returned as an advisory cap; enforce it with a bucket
      policy or complete-upload validation.
    """

    client = store._client_or_raise()
    url = client.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": store.bucket,
            "Key": key,
            "ContentType": content_type,
        },
        ExpiresIn=expires_in,
    )

    return {
        "upload_url": url,
        "method": "PUT",
        "headers": {
            "Content-Type": content_type,
        },
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        "max_bytes": max_bytes,
    }
