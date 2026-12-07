"""Quarantine-to-validated workflow (Master Plan §13.2).

Objects uploaded by clients land under ``quarantine/{workspace}/{upload_id}/``.
After validation, they are promoted to ``validated/{workspace}/{document_id}/{version_id}/source.<ext>``.
Workers only read from ``validated/``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from opendoc_ai.ingestion.validate import (
    ValidatedFile,
    ValidationError,
    validate_upload,
)
from opendoc_ai.storage.base import ObjectStore

QUARANTINE_PREFIX = "quarantine/"
VALIDATED_PREFIX = "validated/"


class QuarantineError(Exception):
    """Raised when a quarantine operation fails."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _validate_prefix(key: str, prefix: str) -> None:
    if not key.startswith(prefix):
        raise QuarantineError(
            "INVALID_PREFIX",
            f"Key {key!r} does not start with required prefix {prefix!r}.",
        )


def generate_internal_key(
    workspace_id: str,
    upload_id: str,
    filename: str,
) -> str:
    """Generate a random internal key for quarantine storage.

    The key is opaque and server-generated; never derived from user filenames.
    """

    if not workspace_id or not upload_id:
        raise ValueError("workspace_id and upload_id must be non-empty")

    suffix = ""
    if "." in filename:
        suffix = "." + filename.rsplit(".", 1)[1].lower()

    random_part = secrets.token_urlsafe(16)
    return f"{QUARANTINE_PREFIX}{workspace_id}/{upload_id}/{random_part}{suffix}"


def move_object(store: ObjectStore, src: str, dst: str) -> str:
    """Move an object from src to dst within the store.

    Delete-first claim: the source is removed *before* the destination is
    written, so a concurrent mover either loses the claim (source already
    gone → ``OBJECT_NOT_FOUND``) or is the sole writer of ``dst``. If the
    destination put fails, the source is restored best-effort so the object
    is not lost.
    """

    if not store.exists(src):
        raise QuarantineError("OBJECT_NOT_FOUND", f"Source object {src!r} does not exist.")

    data = store.get(src)

    # Claim by deleting the source first.
    store.delete(src)

    try:
        store.put(dst, data)
    except Exception:
        # Best-effort restore so a failed put does not orphan the payload.
        try:
            store.put(src, data)
        except Exception:  # noqa: BLE001 - best effort restore
            pass
        raise
    return dst


@dataclass(frozen=True)
class PromotedObject:
    validated_key: str
    workspace_id: str
    document_id: str
    document_version_id: str
    sha256: str
    mime_type: str
    size_bytes: int
    page_count: int


def promote_from_quarantine(
    store: ObjectStore,
    quarantine_key: str,
    *,
    workspace_id: str,
    document_id: str,
    document_version_id: str,
    filename: str,
    declared_mime: str | None = None,
    max_bytes: int = 50 * 1024 * 1024,
    max_pages: int = 300,
    max_decompression_ratio: float = 100.0,
    max_uncompressed_bytes: int | None = None,
    delete_on_failure: bool = True,
) -> PromotedObject:
    """Validate a quarantined object and move it to validated/.

    Returns metadata about the promoted object. Raises :class:`QuarantineError`
    for structural failures (missing object, invalid prefix) and
    :class:`ValidationError` for content validation failures.

    When ``delete_on_failure`` is True (default), the source object is deleted
    if validation fails. This prevents accumulation of invalid files.
    """

    _validate_prefix(quarantine_key, QUARANTINE_PREFIX)

    if not store.exists(quarantine_key):
        raise QuarantineError(
            "OBJECT_NOT_FOUND",
            f"Quarantined object {quarantine_key!r} does not exist.",
        )

    data = store.get(quarantine_key)

    try:
        validated = validate_upload(
            filename,
            data,
            declared_mime=declared_mime,
            max_bytes=max_bytes,
            max_pages=max_pages,
            max_decompression_ratio=max_decompression_ratio,
            max_uncompressed_bytes=max_uncompressed_bytes,
        )
    except ValidationError:
        if delete_on_failure:
            try:
                store.delete(quarantine_key)
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        raise

    ext = validated.extension or ""
    validated_key = (
        f"{VALIDATED_PREFIX}{workspace_id}/{document_id}/{document_version_id}/source{ext}"
    )

    move_object(store, quarantine_key, validated_key)

    return PromotedObject(
        validated_key=validated_key,
        workspace_id=workspace_id,
        document_id=document_id,
        document_version_id=document_version_id,
        sha256=validated.sha256,
        mime_type=validated.mime_type,
        size_bytes=validated.size_bytes,
        page_count=validated.page_count,
    )
