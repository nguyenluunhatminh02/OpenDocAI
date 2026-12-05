"""Error taxonomy (Master Plan §19.4).

Defines the 14 canonical error codes and provides mapping from common
exceptions to those codes. Public error messages must be safe; stack
traces belong in internal logs only.
"""

from __future__ import annotations

from typing import Type

__all__ = [
    "ERROR_CODES",
    "ErrorCode",
    "classify_exception",
    "error_payload",
    "is_valid_error_code",
]

ErrorCode = str

# §19.4 canonical codes, also exposed as module-level constants.
INVALID_FILE: ErrorCode = "INVALID_FILE"
UNSUPPORTED_FORMAT: ErrorCode = "UNSUPPORTED_FORMAT"
FILE_TOO_LARGE: ErrorCode = "FILE_TOO_LARGE"
PAGE_LIMIT_EXCEEDED: ErrorCode = "PAGE_LIMIT_EXCEEDED"
PASSWORD_PROTECTED: ErrorCode = "PASSWORD_PROTECTED"
PARSER_TIMEOUT: ErrorCode = "PARSER_TIMEOUT"
OCR_FAILED: ErrorCode = "OCR_FAILED"
LAYOUT_FAILED: ErrorCode = "LAYOUT_FAILED"
TABLE_EXTRACTION_FAILED: ErrorCode = "TABLE_EXTRACTION_FAILED"
STORAGE_UNAVAILABLE: ErrorCode = "STORAGE_UNAVAILABLE"
QUEUE_UNAVAILABLE: ErrorCode = "QUEUE_UNAVAILABLE"
MODEL_LOAD_FAILED: ErrorCode = "MODEL_LOAD_FAILED"
RESOURCE_LIMIT_EXCEEDED: ErrorCode = "RESOURCE_LIMIT_EXCEEDED"
INTERNAL_ERROR: ErrorCode = "INTERNAL_ERROR"

ERROR_CODES: tuple[ErrorCode, ...] = (
    INVALID_FILE,
    UNSUPPORTED_FORMAT,
    FILE_TOO_LARGE,
    PAGE_LIMIT_EXCEEDED,
    PASSWORD_PROTECTED,
    PARSER_TIMEOUT,
    OCR_FAILED,
    LAYOUT_FAILED,
    TABLE_EXTRACTION_FAILED,
    STORAGE_UNAVAILABLE,
    QUEUE_UNAVAILABLE,
    MODEL_LOAD_FAILED,
    RESOURCE_LIMIT_EXCEEDED,
    INTERNAL_ERROR,
)


def error_payload(code: ErrorCode, message: str, request_id: str) -> dict:
    """Build the public error body: ``{code, message, request_id, details}``.

    Matches the JSON shape returned by the API's ``_error`` helper so every
    surface (API, worker events, future gRPC) shares one taxonomy.
    """
    return {
        "code": code,
        "message": message,
        "request_id": request_id,
        "details": {},
    }

_EXCEPTION_MAP: list[tuple[Type[BaseException], ErrorCode]] = []


def register_exception_mapping(exc_type: Type[BaseException], code: ErrorCode) -> None:
    if code not in ERROR_CODES:
        raise ValueError(f"Unknown error code: {code}")
    _EXCEPTION_MAP.append((exc_type, code))


def classify_exception(exc: BaseException) -> ErrorCode:
    for exc_type, code in reversed(_EXCEPTION_MAP):
        if isinstance(exc, exc_type):
            return code
    return "INTERNAL_ERROR"


def is_valid_error_code(code: str) -> bool:
    return code in ERROR_CODES


try:
    from opendoc_ai.ingestion.validate import ValidationError
    register_exception_mapping(ValidationError, "INVALID_FILE")
except ImportError:
    pass

try:
    import socket
    register_exception_mapping(socket.timeout, "PARSER_TIMEOUT")
    register_exception_mapping(TimeoutError, "PARSER_TIMEOUT")
except ImportError:
    pass

try:
    from opendoc_ai.storage.base import StorageError
    register_exception_mapping(StorageError, "STORAGE_UNAVAILABLE")
except ImportError:
    pass

try:
    from opendoc_ai.workers.worker import QueueError
    register_exception_mapping(QueueError, "QUEUE_UNAVAILABLE")
except ImportError:
    pass

try:
    from opendoc_ai.engines.base import EngineLoadError
    register_exception_mapping(EngineLoadError, "MODEL_LOAD_FAILED")
except ImportError:
    pass

try:
    from opendoc_ai.engines.ocr.base import OCRError
    register_exception_mapping(OCRError, "OCR_FAILED")
except ImportError:
    pass

try:
    from opendoc_ai.layout.detector import LayoutError
    register_exception_mapping(LayoutError, "LAYOUT_FAILED")
except ImportError:
    pass

try:
    from opendoc_ai.tables.extractor import TableExtractionError
    register_exception_mapping(TableExtractionError, "TABLE_EXTRACTION_FAILED")
except ImportError:
    pass

try:
    from opendoc_ai.security.sandbox import ResourceLimitExceeded
    register_exception_mapping(ResourceLimitExceeded, "RESOURCE_LIMIT_EXCEEDED")
except ImportError:
    pass
