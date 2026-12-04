"""Upload validation (Master Plan §10.2 Stage A/B, §17.2, §13.2).

Validation happens on the *bytes* before anything is handed to a parser.
Never trust the filename or the declared content type alone: check magic bytes.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
import zlib
from dataclasses import dataclass

import pymupdf

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
ZIP_MAGIC = b"PK\x03\x04"
GZIP_MAGIC = b"\x1f\x8b"

EXTENSION_TO_MIME = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

MIME_TO_EXTENSION = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}


class ValidationError(Exception):
    """Raised when an upload must be rejected. ``code`` maps to §19.4."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ValidatedFile:
    mime_type: str
    size_bytes: int
    sha256: str
    page_count: int
    extension: str


def _detect_mime(data: bytes) -> str | None:
    if data.startswith(PDF_MAGIC):
        return "application/pdf"
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    return None


def _bomb_cap(data: bytes, max_ratio: float, max_uncompressed_bytes: int | None) -> int:
    ratio_cap = int(len(data) * max_ratio)
    if max_uncompressed_bytes is not None:
        return min(ratio_cap, max_uncompressed_bytes)
    return ratio_cap


def _gzip_uncompressed_size(data: bytes, *, cap: int) -> int:
    total = 0
    payload = data
    while payload.startswith(GZIP_MAGIC):
        decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        pos = 0
        step = 65536
        while pos < len(payload):
            buf = payload[pos : pos + step]
            pos += step
            while buf:
                total += len(decompressor.decompress(buf, max_length=step))
                if total > cap:
                    raise ValidationError(
                        "DECOMPRESSION_BOMB",
                        f"Payload expands beyond {cap} uncompressed bytes.",
                    )
                buf = decompressor.unconsumed_tail
        total += len(decompressor.flush())
        if total > cap:
            raise ValidationError(
                "DECOMPRESSION_BOMB",
                f"Payload expands beyond {cap} uncompressed bytes.",
            )
        payload = decompressor.unused_data
    return total


def check_decompression_ratio(
    data: bytes,
    *,
    max_ratio: float,
    max_uncompressed_bytes: int | None = None,
) -> int | None:
    """Return the uncompressed size when ``data`` is a zip/gzip container.

    Returns ``None`` for payloads that are not zip/gzip containers. Raises
    :class:`ValidationError` with code ``DECOMPRESSION_BOMB`` when the declared
    uncompressed size exceeds ``max_ratio`` times the stored size or, when set,
    ``max_uncompressed_bytes``.
    """

    cap = _bomb_cap(data, max_ratio, max_uncompressed_bytes)

    if data.startswith(ZIP_MAGIC):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                uncompressed = sum(info.file_size for info in zf.infolist())
        except zipfile.BadZipFile:
            return None
    elif data.startswith(GZIP_MAGIC):
        uncompressed = _gzip_uncompressed_size(data, cap=cap)
    else:
        return None

    if uncompressed > cap:
        raise ValidationError(
            "DECOMPRESSION_BOMB",
            f"Payload expands to {uncompressed} bytes; limit is {cap} bytes.",
        )
    return uncompressed


def validate_upload(
    filename: str,
    data: bytes,
    *,
    declared_mime: str | None = None,
    max_bytes: int,
    max_pages: int,
    allowed_mime_types: tuple[str, ...] = ("application/pdf", "image/png", "image/jpeg"),
    max_decompression_ratio: float = 100.0,
    max_uncompressed_bytes: int | None = None,
) -> ValidatedFile:
    if not data:
        raise ValidationError("INVALID_FILE", "File is empty.")

    if len(data) > max_bytes:
        raise ValidationError(
            "FILE_TOO_LARGE",
            f"File is {len(data)} bytes; limit is {max_bytes} bytes.",
        )

    check_decompression_ratio(
        data, max_ratio=max_decompression_ratio, max_uncompressed_bytes=max_uncompressed_bytes
    )

    suffix = ""
    if "." in filename:
        suffix = "." + filename.rsplit(".", 1)[1].lower()

    detected = _detect_mime(data)
    if detected is None:
        raise ValidationError("UNSUPPORTED_FORMAT", "File signature is not PDF/PNG/JPEG.")

    if declared_mime and declared_mime != detected:
        raise ValidationError(
            "INVALID_FILE",
            f"Declared content type {declared_mime!r} does not match signature {detected!r}.",
        )

    if detected not in allowed_mime_types:
        raise ValidationError("UNSUPPORTED_FORMAT", f"Unsupported content type {detected!r}.")

    page_count = 1
    if detected == "application/pdf":
        try:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise ValidationError(
                        "PASSWORD_PROTECTED", "Encrypted PDFs are not supported yet."
                    )
                page_count = doc.page_count
        except ValidationError:
            raise
        except Exception as exc:  # malformed PDF
            raise ValidationError("INVALID_FILE", f"Cannot parse PDF: {exc}") from exc

        if page_count == 0:
            raise ValidationError("INVALID_FILE", "PDF has no pages.")
        if page_count > max_pages:
            raise ValidationError(
                "PAGE_LIMIT_EXCEEDED",
                f"PDF has {page_count} pages; limit is {max_pages}.",
            )

    return ValidatedFile(
        mime_type=detected,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        page_count=page_count,
        extension=suffix or MIME_TO_EXTENSION.get(detected, ""),
    )
