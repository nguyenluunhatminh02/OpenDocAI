"""Tests for structured JSON logging (``opendoc_ai.observability.logging``)."""

from __future__ import annotations

import json
import logging

import pytest

from opendoc_ai.observability.logging import (
    REDACTED,
    STANDARD_FIELDS,
    JsonFormatter,
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    log_context,
    log_event,
)


def _record_to_json(record: logging.LogRecord) -> dict:
    line = JsonFormatter().format(record)
    return json.loads(line)


def test_log_event_emits_single_line_json_with_required_fields(caplog):
    clear_log_context()
    logger = get_logger("tests.logging.fields")
    caplog.set_level(logging.INFO, logger="tests.logging.fields")

    log_event(logger, "document.processed", document_id="doc_1", page_count=3)

    assert len(caplog.records) == 1
    raw = JsonFormatter().format(caplog.records[0])

    assert "\n" not in raw
    payload = json.loads(raw)

    assert payload["event"] == "document.processed"
    assert payload["level"] == "INFO"
    assert payload["service"]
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

    assert payload["user_id"] == "u_42"
    assert payload["password"] == REDACTED
    assert payload["token"] == REDACTED
    assert payload["api_key"] == REDACTED
    assert payload["config"]["password"] == REDACTED
    assert payload["config"]["region"] == "ap-southeast-1"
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
    assert payload["raw_bytes"] == "<bytes>"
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
    assert len(second) == 1
    assert logging.getLogger().level == logging.WARNING


def test_get_logger_uses_given_name():
    logger = get_logger("opendoc_ai.custom")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "opendoc_ai.custom"


def test_standard_fields_enumerated():
    required = {
        "request_id",
        "processing_run_id",
        "document_id",
        "stage",
        "engine",
        "duration_ms",
        "error_code",
    }
    assert required.issubset(set(STANDARD_FIELDS))


def test_log_context_propagates_standard_fields(caplog):
    clear_log_context()
    logger = get_logger("tests.logging.context")
    caplog.set_level(logging.INFO, logger="tests.logging.context")

    with log_context(
        request_id="req_1",
        processing_run_id="run_42",
        document_id="doc_7",
        stage="ocr",
        engine="paddle",
        duration_ms=123.4,
        error_code="OCR_FAILED",
    ):
        log_event(logger, "pipeline.stage_complete", page_count=2)

    payload = _record_to_json(caplog.records[0])
    assert payload["request_id"] == "req_1"
    assert payload["processing_run_id"] == "run_42"
    assert payload["document_id"] == "doc_7"
    assert payload["stage"] == "ocr"
    assert payload["engine"] == "paddle"
    assert payload["duration_ms"] == 123.4
    assert payload["error_code"] == "OCR_FAILED"
    assert payload["page_count"] == 2


def test_explicit_fields_override_context(caplog):
    clear_log_context()
    logger = get_logger("tests.logging.override")
    caplog.set_level(logging.INFO, logger="tests.logging.override")

    with log_context(request_id="ctx_req", stage="extract"):
        log_event(logger, "stage.done", request_id="explicit_req", stage="ocr")

    payload = _record_to_json(caplog.records[0])
    assert payload["request_id"] == "explicit_req"
    assert payload["stage"] == "ocr"


def test_bind_and_clear_log_context(caplog):
    clear_log_context()
    logger = get_logger("tests.logging.bind")
    caplog.set_level(logging.INFO, logger="tests.logging.bind")

    bind_log_context(request_id="bound_req", document_id="doc_1")
    log_event(logger, "event.one")
    clear_log_context()
    log_event(logger, "event.two")

    assert len(caplog.records) == 2
    first = _record_to_json(caplog.records[0])
    second = _record_to_json(caplog.records[1])
    assert first["request_id"] == "bound_req"
    assert first["document_id"] == "doc_1"
    assert "request_id" not in second or second.get("request_id") is None


def test_context_redaction_applies_to_context_fields(caplog):
    clear_log_context()
    logger = get_logger("tests.logging.ctx_redact")
    caplog.set_level(logging.INFO, logger="tests.logging.ctx_redact")

    bind_log_context(request_id="req_x")
    log_event(logger, "test", api_key="secret-key", text="doc content")

    payload = _record_to_json(caplog.records[0])
    assert payload["api_key"] == REDACTED
    assert payload["text"] == REDACTED
    assert payload["request_id"] == "req_x"
