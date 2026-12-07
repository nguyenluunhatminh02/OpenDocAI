"""Tests for LLM extraction gate."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from opendoc_ai.extraction.llm_gate import (
    DEFAULT_FIELD_HINTS,
    LlmClient,
    LlmError,
    LlmKieExtractor,
    maybe_llm_extract,
)


class MockSettings:
    """Mock settings object for testing."""

    def __init__(
        self,
        llm_provider=None,
        llm_api_key=None,
        llm_model=None,
        llm_base_url=None,
        llm_timeout_seconds=30.0,
        llm_max_tokens=1024,
        llm_temperature=0.0,
        llm_extra_headers=None,
    ):
        self.llm_provider = llm_provider
        self.llm_api_key = llm_api_key
        self.llm_model = llm_model
        self.llm_base_url = llm_base_url
        self.llm_timeout_seconds = llm_timeout_seconds
        self.llm_max_tokens = llm_max_tokens
        self.llm_temperature = llm_temperature
        self.llm_extra_headers = llm_extra_headers or ()


def test_provider_unset_returns_none():
    """When llm_provider is not set, maybe_llm_extract returns None."""
    settings = MockSettings(llm_provider=None)
    document = "Some invoice text"
    existing_kie = {"invoice_number": {"value": "INV-001", "status": "found"}}

    result = maybe_llm_extract(settings, document, existing_kie)

    assert result is None


def test_provider_empty_string_returns_none():
    """When llm_provider is empty string, maybe_llm_extract returns None."""
    settings = MockSettings(llm_provider="")
    document = "Some invoice text"

    result = maybe_llm_extract(settings, document, None)

    assert result is None


def test_fake_client_success_merge():
    """LLM extraction succeeds and merges with existing KIE results."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
        llm_base_url="https://api.test.com/v1",
    )

    document = "Invoice INV-123 from ACME Corp, total $500.00, date 2024-01-15"

    existing_kie = {
        "invoice_number": {"value": "INV-123", "status": "found", "source": "rules"},
        "total": {"value": None, "status": "not_found"},
    }

    mock_response = {
        "choices": [
            {
                "message": {
                    "content": '{"invoice_number": "INV-123", "total": 500.00, "vendor": "ACME Corp"}'
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        result = maybe_llm_extract(settings, document, existing_kie)

    assert result is not None
    assert "llm" in result
    assert result["llm"]["status"] == "success"
    assert result["llm"]["fields_extracted"] == 3

    # Rule-based value kept
    assert result["invoice_number"]["value"] == "INV-123"
    assert result["invoice_number"]["source"] == "rules"

    # LLM filled gap
    assert result["total"]["value"] == 500.00
    assert result["total"]["source"] == "llm"

    # LLM added new field
    assert result["vendor"]["value"] == "ACME Corp"
    assert result["vendor"]["source"] == "llm"


def test_client_exception_returns_error_dict():
    """When LLM client raises exception, returns error dict without raising."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = "Some invoice text"
    existing_kie = {"invoice_number": {"value": "INV-001", "status": "found"}}

    with patch.object(LlmClient, "chat_completion", side_effect=LlmError("Connection failed")):
        result = maybe_llm_extract(settings, document, existing_kie)

    assert result is not None
    assert "llm" in result
    assert result["llm"]["status"] == "error"
    assert result["llm"]["error_code"] == "LLM_UNAVAILABLE"

    # Existing KIE preserved
    assert result["invoice_number"]["value"] == "INV-001"


def test_client_timeout_returns_error_dict():
    """When LLM client times out, returns error dict without raising."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
        llm_timeout_seconds=1.0,
    )

    document = "Some invoice text"

    with patch.object(LlmClient, "chat_completion", side_effect=LlmError("Timeout")):
        result = maybe_llm_extract(settings, document, None)

    assert result is not None
    assert result["llm"]["status"] == "error"
    assert result["llm"]["error_code"] == "LLM_UNAVAILABLE"


def test_conflict_keeps_rule_based():
    """When LLM and rules disagree, rule-based value is kept with llm_value for review."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = "Invoice INV-999 from Test Corp"

    existing_kie = {
        "invoice_number": {"value": "INV-001", "status": "found", "source": "rules"},
    }

    mock_response = {
        "choices": [
            {
                "message": {
                    "content": '{"invoice_number": "INV-999"}'
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        result = maybe_llm_extract(settings, document, existing_kie)

    assert result is not None
    # Rule-based value kept
    assert result["invoice_number"]["value"] == "INV-001"
    assert result["invoice_number"]["source"] == "rules"
    # LLM value preserved for review
    assert result["invoice_number"]["llm_value"] == "INV-999"


def test_empty_document_returns_skipped():
    """When document is empty, LLM extraction is skipped."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = ""
    existing_kie = {"invoice_number": {"value": "INV-001", "status": "found"}}

    result = maybe_llm_extract(settings, document, existing_kie)

    assert result is not None
    assert result["llm"]["status"] == "skipped"
    assert result["llm"]["reason"] == "empty_document"
    # Existing KIE preserved
    assert result["invoice_number"]["value"] == "INV-001"


def test_no_existing_kie_uses_default_hints():
    """When no existing KIE, uses default field hints."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = "Invoice INV-123, total $500, date 2024-01-15, vendor ACME"

    mock_response = {
        "choices": [
            {
                "message": {
                    "content": '{"invoice_number": "INV-123", "total": 500, "date": "2024-01-15", "vendor": "ACME"}'
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response) as mock_chat:
        result = maybe_llm_extract(settings, document, None)

    assert result is not None
    assert result["llm"]["status"] == "success"
    # All default hints extracted
    assert "invoice_number" in result
    assert "total" in result
    assert "date" in result
    assert "vendor" in result


def test_llm_client_initialization():
    """LlmClient initializes correctly from settings."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
        llm_model="gpt-4",
        llm_base_url="https://custom.api.com/v1",
        llm_timeout_seconds=60.0,
        llm_max_tokens=2048,
        llm_temperature=0.5,
        llm_extra_headers={"X-Custom": "value"},
    )

    client = LlmClient(settings)

    assert client.api_key == "test-key"
    assert client.model == "gpt-4"
    assert client.base_url == "https://custom.api.com/v1"
    assert client.timeout == 60.0
    assert client.max_tokens == 2048
    assert client.temperature == 0.5
    assert client.extra_headers == {"X-Custom": "value"}


def test_llm_kie_extractor_parse_error():
    """LlmKieExtractor raises LlmError on invalid JSON response."""
    settings = MockSettings(llm_provider="openai", llm_api_key="test-key")
    client = LlmClient(settings)
    extractor = LlmKieExtractor(client)

    mock_response = {
        "choices": [
            {
                "message": {
                    "content": "This is not valid JSON"
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        with pytest.raises(LlmError, match="not valid JSON"):
            extractor.extract("Some text", ["field1"])


def test_llm_kie_extractor_missing_choices():
    """LlmKieExtractor raises LlmError when response missing choices."""
    settings = MockSettings(llm_provider="openai", llm_api_key="test-key")
    client = LlmClient(settings)
    extractor = LlmKieExtractor(client)

    mock_response = {}

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        with pytest.raises(LlmError, match="missing expected fields"):
            extractor.extract("Some text", ["field1"])


def test_unexpected_exception_returns_error_dict():
    """Unexpected exceptions are caught and return error dict."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = "Some invoice text"

    with patch.object(LlmClient, "__init__", side_effect=RuntimeError("Unexpected")):
        result = maybe_llm_extract(settings, document, None)

    assert result is not None
    assert result["llm"]["status"] == "error"
    assert result["llm"]["error_code"] == "LLM_UNAVAILABLE"


def test_document_text_extraction_from_canonical():
    """Document text extraction works with canonical document structure."""
    from opendoc_ai.extraction.llm_gate import _extract_document_text

    class MockElement:
        def __init__(self, text):
            self.text = text

    class MockPage:
        def __init__(self, elements):
            self.elements = elements

    class MockDocument:
        def __init__(self, pages):
            self.pages = pages

    doc = MockDocument([
        MockPage([MockElement("First line"), MockElement("Second line")]),
        MockPage([MockElement("Third line")]),
    ])

    text = _extract_document_text(doc)
    assert "First line" in text
    assert "Second line" in text
    assert "Third line" in text


def test_document_text_extraction_from_list():
    """Document text extraction works with list of dicts."""
    from opendoc_ai.extraction.llm_gate import _extract_document_text

    doc = [
        {"text": "Line 1"},
        {"text": "Line 2"},
        {"text": ""},
        {"text": "Line 3"},
    ]

    text = _extract_document_text(doc)
    assert "Line 1" in text
    assert "Line 2" in text
    assert "Line 3" in text


def test_merge_preserves_existing_metadata():
    """Merge preserves existing field metadata when filling gaps."""
    settings = MockSettings(
        llm_provider="openai",
        llm_api_key="test-key",
    )

    document = "Invoice with total $500"

    existing_kie = {
        "total": {
            "value": None,
            "status": "not_found",
            "source": "rules",
            "evidence": {"page": 1},
        },
    }

    mock_response = {
        "choices": [
            {
                "message": {
                    "content": '{"total": 500}'
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        result = maybe_llm_extract(settings, document, existing_kie)

    assert result is not None
    # Metadata preserved
    assert result["total"]["evidence"] == {"page": 1}
    assert result["total"]["source"] == "llm"
    assert result["total"]["value"] == 500
