"""Structured JSON logging for OpenDoc AI (Master Plan §19.1).

Every log event is emitted as a single line of JSON with a fixed set of
standard fields plus any caller-supplied extras. Standard fields cover
the observability baseline the Master Plan requires:

- ``timestamp`` (ISO-8601, UTC)
- ``level``
- ``service``
- ``request_id``
- ``processing_run_id``
- ``document_id``
- ``stage``
- ``engine``
- ``duration_ms``
- ``error_code``

Security:

- Raw document content (``text``, ``content``, ``raw``, ``body``, etc.) is
  replaced with :data:`REDACTED`.
- Sensitive keys (containing ``secret``, ``token``, ``password``,
  ``apikey``, ``accesskey``, ``authorization``, ``credential``) are
  replaced with :data:`REDACTED`.
- Non-serializable values are logged as ``"<TypeName>"`` rather than
  dumping their content.

Context:

Use :class:`LogContext` (or :func:`bind_log_context` / :func:`clear_log_context`)
to propagate per-request identifiers through a call stack without passing
them explicitly to every :func:`log_event` call. Explicit fields passed to
:func:`log_event` always win over context values.

Usage::

    from opendoc_ai.observability.logging import (
        LogContext, bind_log_context, configure_logging,
        get_logger, log_event,
    )

    configure_logging("INFO")
    logger = get_logger(__name__)
    bind_log_context(request_id="req_1", document_id="doc_42")
    log_event(logger, "document.processed", page_count=3)
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

__all__ = [
    "REDACTED",
    "STANDARD_FIELDS",
    "LogContext",
    "JsonFormatter",
    "bind_log_context",
    "clear_log_context",
    "configure_logging",
    "get_log_context",
    "get_logger",
    "log_context",
    "log_event",
]

REDACTED = "***REDACTED***"

_DEFAULT_SERVICE = "opendoc-ai"
_SERVICE_ENV = "OPENDOC_SERVICE_NAME"

_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "apikey",
    "accesskey",
    "authorization",
    "credential",
)

_CONTENT_KEYS: frozenset[str] = frozenset(
    {
        "text",
        "content",
        "raw",
        "rawtext",
        "doctext",
        "documenttext",
        "pagetext",
        "ocrtext",
        "extractedtext",
        "body",
        "html",
        "markdown",
    }
)

STANDARD_FIELDS: tuple[str, ...] = (
    "request_id",
    "processing_run_id",
    "document_id",
    "stage",
    "engine",
    "duration_ms",
    "error_code",
)

_HANDLER_MARKER = "_opendoc_json_handler"


@dataclass
class LogContext:
    request_id: str | None = None
    processing_run_id: str | None = None
    document_id: str | None = None
    stage: str | None = None
    engine: str | None = None
    duration_ms: float | None = None
    error_code: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in STANDARD_FIELDS:
            value = getattr(self, name, None)
            if value is not None:
                out[name] = value
        if self.extra:
            out.update(self.extra)
        return out


_log_context: contextvars.ContextVar[LogContext | None] = contextvars.ContextVar(
    "opendoc_log_context", default=None
)


def get_log_context() -> LogContext | None:
    return _log_context.get()


def bind_log_context(**fields: Any) -> LogContext:
    current = _log_context.get() or LogContext()
    extra = dict(current.extra)
    for key, value in fields.items():
        if hasattr(LogContext, key) and key != "extra":
            setattr(current, key, value)
        else:
            extra[key] = value
    current.extra = extra
    _log_context.set(current)
    return current


def clear_log_context() -> None:
    _log_context.set(None)


@contextmanager
def log_context(**fields: Any) -> Iterator[LogContext]:
    previous = _log_context.get()
    ctx = bind_log_context(**fields)
    try:
        yield ctx
    finally:
        _log_context.set(previous)


def _normalize_key(key: str) -> str:
    return "".join(ch for ch in key.lower() if ch.isalnum())


def _is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(key)
    return any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def _is_content_key(key: str) -> bool:
    return _normalize_key(key) in _CONTENT_KEYS


def _sanitize_value(key: str, value: Any) -> Any:
    if _is_sensitive_key(key) or _is_content_key(key):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): _sanitize_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(key, item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return f"<{type(value).__name__}>"


def _sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    return {str(k): _sanitize_value(str(k), v) for k, v in fields.items()}


def _service_name() -> str:
    return os.environ.get(_SERVICE_ENV) or _DEFAULT_SERVICE


def _format_timestamp(created: float) -> str:
    return datetime.fromtimestamp(created, tz=timezone.utc).isoformat()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _format_timestamp(record.created),
            "level": record.levelname,
            "service": _service_name(),
            "logger": record.name,
        }

        ctx = _log_context.get()
        if ctx is not None:
            payload.update(_sanitize_fields(ctx.to_dict()))

        structured = getattr(record, "_opendoc_fields", None)
        if isinstance(structured, dict):
            event = structured.get("event", record.getMessage())
            payload["event"] = event
            baked_ctx = structured.get("context")
            if isinstance(baked_ctx, dict):
                payload.update(baked_ctx)
            payload.update(structured.get("fields", {}))
        else:
            payload["event"] = record.getMessage()

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )


def configure_logging(level: int | str = logging.INFO) -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            root.removeHandler(handler)
            handler.close()

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter())
    setattr(handler, _HANDLER_MARKER, True)
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(name or "opendoc_ai")


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    _level: int = logging.INFO,
    **fields: Any,
) -> None:
    safe_fields = _sanitize_fields(fields)
    ctx = _log_context.get()
    ctx_snapshot = _sanitize_fields(ctx.to_dict()) if ctx is not None else None
    logger.log(
        _level,
        event,
        extra={
            "_opendoc_fields": {
                "event": event,
                "fields": safe_fields,
                "context": ctx_snapshot,
            }
        },
    )
