"""Observability primitives: logging, errors, metrics, tracing."""

from __future__ import annotations

from opendoc_ai.observability.errors import (
    ERROR_CODES,
    ErrorCode,
    classify_exception,
    is_valid_error_code,
)
from opendoc_ai.observability.logging import (
    REDACTED,
    STANDARD_FIELDS,
    JsonFormatter,
    LogContext,
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_log_context,
    get_logger,
    log_context,
    log_event,
)
from opendoc_ai.observability.tracing import (
    OTEL_AVAILABLE,
    span_context,
    start_span,
)

__all__ = [
    "ERROR_CODES",
    "ErrorCode",
    "OTEL_AVAILABLE",
    "REDACTED",
    "STANDARD_FIELDS",
    "JsonFormatter",
    "LogContext",
    "bind_log_context",
    "classify_exception",
    "clear_log_context",
    "configure_logging",
    "get_log_context",
    "get_logger",
    "is_valid_error_code",
    "log_context",
    "log_event",
    "span_context",
    "start_span",
]
