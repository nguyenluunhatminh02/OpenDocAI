"""Tests for structured JSON logging (``opendoc_ai.observability.logging``)."""

from __future__ import annotations

import json
import logging

import pytest

from opendoc_ai.observability.logging import (
    REDACTED,
    JsonFormatter,
    configure_logging,
    get_logger,
    log_event,
)


def _record_to_json(record: logging.LogRecord) -> dict:
    """Render a captured LogRecord through JsonFormatter and parse it back."""

    line = JsonFormatter().format(record)
    return json.loads(line)


def test_log_event_emits_single_line_json_with_required_fields(caplog):
    logger = get_logger("tests.logging.fields")
    caplog.set_level(logging.INFO, logger="tests.logging.fields")

    log_event(logger, "document.processed", document_id="doc_1", page_count=3)

    assert len(caplog.records) == 1
    raw = JsonFormatter().format(caplog.records[0])

    # Must be one physical line of JSON.
    assert "\n" not in raw
    payload = json.loads(raw)

    assert payload["event"] == "document.processed"
    assert payload["level"] == "INFO"
    assert payload["service"]  # non-empty service tag
    assert payload["timestamp"]
    assert payload["document_id"] == "doc_1"
    assert payload["page_count"] == 3


def test_password_and_secret_keys_are_redacted(caplog):
    logger = get_logger("tests.logging.redact")
    caplog.set_level(logging.INFO, logger="tests.logging.redact")

    log_event(
        logger,
        "auth.login_failed",
        user_id="u_42",
        password="hunter2",
        token="abc.def.ghi",
        api_key="sk-live-123",
        config={"password": "nested-secret", "region": "ap-southeast-1"},
    )

    payload = _record_to_json(caplog.records[0])

    assert payload["user_id"] == "u_42"  # non-sensitive survives
    assert payload["password"] == REDACTED
    assert payload["token"] == REDACTED
    assert payload["api_key"] == REDACTED
    assert payload["config"]["password"] == REDACTED
    assert payload["config"]["region"] == "ap-southeast-1"
    # No raw secret should appear anywhere in the serialized record.
    serialized = json.dumps(payload)
    for secret in ("hunter2", "abc.def.ghi", "sk-live-123", "nested-secret"):
        assert secret not in serialized


def test_document_content_is_never_logged(caplog):
    logger = get_logger("tests.logging.content")
    caplog.set_level(logging.INFO, logger="tests.logging.content")

    log_event(
        logger,
        "document.parsed",
        document_id="doc_9",
        text="Toàn văn tài liệu bí mật",
        content="secret body",
        raw_bytes=b"%PDF-1.7 secret bytes",
    )

    payload = _record_to_json(caplog.records[0])

    assert payload["document_id"] == "doc_9"
    assert payload["text"] == REDACTED
    assert payload["content"] == REDACTED
    assert payload["raw_bytes"] == "<bytes>"  # type marker, not the payload
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "Toàn văn tài liệu bí mật" not in serialized
    assert "secret body" not in serialized
    assert "secret bytes" not in serialized


def test_configure_logging_is_idempotent():
    configure_logging("DEBUG")
    first = [h for h in logging.getLogger().handlers if getattr(h, "_opendoc_json_handler", False)]
    assert len(first) == 1
    assert logging.getLogger().level == logging.DEBUG

    configure_logging(logging.WARNING)
    second = [h for h in logging.getLogger().handlers if getattr(h, "_opendoc_json_handler", False)]
    # Re-configuring replaces rather than duplicates our handler.
    assert len(second) == 1
    assert logging.getLogger().level == logging.WARNING


def test_get_logger_uses_given_name():
    logger = get_logger("opendoc_ai.custom")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "opendoc_ai.custom"
