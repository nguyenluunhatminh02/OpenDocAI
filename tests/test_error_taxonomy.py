"""Tests for the §19.4 error taxonomy module."""

from __future__ import annotations

import pytest

from opendoc_ai.observability.errors import (
    ERROR_CODES,
    classify_exception,
    is_valid_error_code,
    register_exception_mapping,
)


def test_fourteen_canonical_codes_present() -> None:
    expected = {
        "INVALID_FILE",
        "UNSUPPORTED_FORMAT",
        "FILE_TOO_LARGE",
        "PAGE_LIMIT_EXCEEDED",
        "PASSWORD_PROTECTED",
        "PARSER_TIMEOUT",
        "OCR_FAILED",
        "LAYOUT_FAILED",
        "TABLE_EXTRACTION_FAILED",
        "STORAGE_UNAVAILABLE",
        "QUEUE_UNAVAILABLE",
        "MODEL_LOAD_FAILED",
        "RESOURCE_LIMIT_EXCEEDED",
        "INTERNAL_ERROR",
    }
    assert set(ERROR_CODES) == expected
    assert len(ERROR_CODES) == 14


def test_is_valid_error_code() -> None:
    for code in ERROR_CODES:
        assert is_valid_error_code(code) is True
    assert is_valid_error_code("NOT_A_REAL_CODE") is False
    assert is_valid_error_code("") is False


def test_unmapped_exception_classifies_as_internal() -> None:
    assert classify_exception(RuntimeError("boom")) == "INTERNAL_ERROR"
    assert classify_exception(ValueError("nope")) == "INTERNAL_ERROR"
    assert classify_exception(Exception("x")) == "INTERNAL_ERROR"


def test_custom_mapping_routes_to_code() -> None:
    class StorageBoom(Exception):
        pass

    register_exception_mapping(StorageBoom, "STORAGE_UNAVAILABLE")
    assert classify_exception(StorageBoom()) == "STORAGE_UNAVAILABLE"


def test_subclass_inherits_parent_mapping() -> None:
    class BaseExc(Exception):
        pass

    class ChildExc(BaseExc):
        pass

    register_exception_mapping(BaseExc, "QUEUE_UNAVAILABLE")
    assert classify_exception(ChildExc()) == "QUEUE_UNAVAILABLE"


def test_register_invalid_code_raises() -> None:
    with pytest.raises(ValueError):
        register_exception_mapping(RuntimeError, "NOT_A_CODE")


def test_timeout_mapping_via_stdlib() -> None:
    assert classify_exception(TimeoutError("x")) == "PARSER_TIMEOUT"


def test_validation_error_mapping() -> None:
    from opendoc_ai.ingestion.validate import ValidationError

    assert classify_exception(ValidationError("INVALID_FILE", "x")) == "INVALID_FILE"
