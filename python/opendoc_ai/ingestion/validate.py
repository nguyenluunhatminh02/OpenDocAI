"""Upload validation (Master Plan §10.2 Stage A/B, §17.2).

Validation happens on the *bytes* before anything is handed to a parser.
Never trust the filename or the declared content type alone: check magic bytes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pymupdf

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

EXTENSION_TO_MIME = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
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


def validate_upload(
    filename: str,
    data: bytes,
    *,
    declared_mime: str | None = None,
    max_bytes: int,
    max_pages: int,
    allowed_mime_types: tuple[str, ...] = ("application/pdf", "image/png", "image/jpeg"),
) -> ValidatedFile:
    if not data:
        raise ValidationError("INVALID_FILE", "File is empty.")

    if len(data) > max_bytes:
        raise ValidationError(
            "FILE_TOO_LARGE",
            f"File is {len(data)} bytes; limit is {max_bytes} bytes.",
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
        extension=suffix or EXTENSION_TO_MIME.get(detected, ""),
    )
