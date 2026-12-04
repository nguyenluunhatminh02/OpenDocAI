"""Structured JSON logging for OpenDoc AI.

Mọi log đi qua module này được phát ra dưới dạng **một dòng JSON duy nhất**
(one-line JSON) với các trường cố định: ``timestamp``, ``level``, ``service``,
``event``. Điều này giúp log dễ parse cho hệ thống thu thập log mà không cần
regex, đồng thời giữ tính tương thích khi chạy local.

Nguyên tắc bảo mật:

- **Không bao giờ** ghi nội dung tài liệu thô (raw document content) vào log.
  Các key như ``text``, ``content``, ``raw_text``... bị thay bằng ``***REDACTED***``.
- Các key nhạy cảm (chứa ``secret``, ``token``, ``password``, ``apikey`` —
  bao gồm cả ``api_key`` sau khi chuẩn hoá) cũng bị che giá trị.
- Giá trị không serialize được (bytes, model Pydantic, object lạ) chỉ được ghi
  dạng ``<TenType>`` thay vì dump nội dung.

Usage::

    from opendoc_ai.observability.logging import (
        configure_logging, get_logger, log_event,
    )

    configure_logging("INFO")
    logger = get_logger(__name__)
    log_event(logger, "document.processed", document_id="doc_1", page_count=3)
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "REDACTED",
    "JsonFormatter",
    "configure_logging",
    "get_logger",
    "log_event",
]

#: Giá trị thay thế cho các trường nhạy cảm / nội dung tài liệu.
REDACTED = "***REDACTED***"

#: Tên dịch vụ mặc định, có thể override bằng biến môi trường.
_DEFAULT_SERVICE = "opendoc-ai"
_SERVICE_ENV = "OPENDOC_SERVICE_NAME"

#: Các mảnh khoá (sau khi chuẩn hoá, bỏ ký tự không phải chữ/số) bị coi là bí mật.
_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "apikey",
    "accesskey",
    "authorization",
    "credential",
)

#: Các key chính xác được coi là nội dung tài liệu (không được log).
#: Dùng so khớp chính xác để tránh nhầm với các key như ``context``.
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

#: Thuộc tính đánh dấu handler do module này cài đặt (để idempotent).
_HANDLER_MARKER = "_opendoc_json_handler"


def _normalize_key(key: str) -> str:
    """Chuẩn hoá tên key: lowercase, chỉ giữ chữ và số.

    ``"api_key"`` -> ``"apikey"``; ``"API-Token"`` -> ``"apitoken"``.
    """

    return "".join(ch for ch in key.lower() if ch.isalnum())


def _is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(key)
    return any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def _is_content_key(key: str) -> bool:
    return _normalize_key(key) in _CONTENT_KEYS


def _sanitize_value(key: str, value: Any) -> Any:
    """Che giá trị của một field trước khi đưa vào log.

    - Key nhạy cảm hoặc key nội dung -> :data:`REDACTED`.
    - Dict/list -> đệ quy, giữ nguyên cấu trúc nhưng che từng phần tử.
    - Kiểu nguyên thuỷ -> giữ nguyên.
    - Kiểu khác (bytes, model, object) -> ``"<TenType>"`` để không lộ nội dung.
    """

    if _is_sensitive_key(key) or _is_content_key(key):
        return REDACTED

    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(str(k), v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(key, item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    # Không dump nội dung của bytes / model / object tuỳ ý.
    return f"<{type(value).__name__}>"


def _sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    return {str(k): _sanitize_value(str(k), v) for k, v in fields.items()}


def _service_name() -> str:
    return os.environ.get(_SERVICE_ENV) or _DEFAULT_SERVICE


def _format_timestamp(created: float) -> str:
    return datetime.fromtimestamp(created, tz=timezone.utc).isoformat()


class JsonFormatter(logging.Formatter):
    """Formatter biến mỗi ``LogRecord`` thành một dòng JSON.

    Nếu record được tạo bởi :func:`log_event`, payload nằm trong
    ``record._opendoc_fields`` và được merge vào JSON. Ngược lại, message
    thông thường được dùng làm ``event``.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _format_timestamp(record.created),
            "level": record.levelname,
            "service": _service_name(),
            "logger": record.name,
        }

        structured = getattr(record, "_opendoc_fields", None)
        if isinstance(structured, dict):
            event = structured.get("event", record.getMessage())
            payload["event"] = event
            payload.update(structured.get("fields", {}))
        else:
            payload["event"] = record.getMessage()

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        # ensure_ascii=False giữ nguyên dấu tiếng Việt; separators loại bỏ
        # khoảng trắng thừa để log gọn và luôn nằm trên một dòng.
        # default=str là lưới an toàn cuối cùng cho giá trị lạ.
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )


def configure_logging(level: int | str = logging.INFO) -> None:
    """Cấu hình root logger để phát JSON ra stdout.

    Hàm này idempotent: gọi nhiều lần không nhân bản handler. Chỉ các handler
    do chính module này cài đặt bị gỡ bỏ, handler của bên khác (ví dụ pytest
    ``caplog``) được giữ nguyên.

    Args:
        level: Mức log, có thể là int (``logging.INFO``) hoặc tên
            (``"DEBUG"``, ``"INFO"``...).
    """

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
    """Trả về logger theo tên, mặc định là logger gốc của package."""

    return logging.getLogger(name or "opendoc_ai")


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    _level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Ghi một sự kiện có cấu trúc dưới dạng JSON một dòng.

    Args:
        logger: Logger đích (thường lấy từ :func:`get_logger`).
        event: Tên sự kiện, ví dụ ``"document.processed"``.
        _level: Mức log (mặc định ``logging.INFO``); dùng tiền tố ``_`` để
            không xung đột với các field nghiệp vụ.
        **fields: Các trường bổ sung. Key nhạy cảm / nội dung bị che tự động
            trước khi ghi.

    Ví dụ::

        log_event(logger, "auth.login_failed", user_id="u1", password="x")
        # -> {"...","event":"auth.login_failed","user_id":"u1",
        #     "password":"***REDACTED***"}
    """

    safe_fields = _sanitize_fields(fields)
    logger.log(
        _level,
        event,
        extra={"_opendoc_fields": {"event": event, "fields": safe_fields}},
    )
