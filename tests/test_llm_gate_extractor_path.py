"""Verify llm_gate.maybe_llm_extract routes through llm_extractor.

llm_extractor used to be dead code: the pipeline only called llm_gate, and
llm_extractor invoked ``client.complete()`` which no LlmClient implements
(the real interface is ``chat_json``). These tests pin the wiring:

- ``maybe_llm_extract`` constructs ``llm_extractor.LlmKieExtractor`` and
  calls ``extract`` (so the defensive evidence/groundedness path runs);
- ``LlmExtractor`` prefers ``chat_json`` over the legacy ``complete`` hook;
- the gate's ``LlmClient.chat_json`` bridge parses the OpenAI envelope and
  normalizes flat ``{field: value}`` bodies for the extractor while keeping
  original JSON value types for the merge.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from opendoc_ai.extraction import llm_extractor, llm_gate
from opendoc_ai.extraction.llm_gate import (
    DEFAULT_FIELD_HINTS,
    LlmClient,
    LlmError,
    maybe_llm_extract,
)


class MockSettings:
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


def _settings(**kwargs) -> MockSettings:
    kwargs.setdefault("llm_provider", "openai")
    kwargs.setdefault("llm_api_key", "test-key")
    kwargs.setdefault("llm_base_url", "https://api.test.com/v1")
    return MockSettings(**kwargs)


def _chat_response(payload: dict) -> dict:
    return {
        "choices": [
            {"message": {"content": json.dumps(payload, ensure_ascii=False)}}
        ]
    }


# ---------------------------------------------------------------------------
# Gate -> llm_extractor wiring
# ---------------------------------------------------------------------------


def test_maybe_llm_extract_calls_llm_extractor_extract():
    """maybe_llm_extract must invoke llm_extractor.LlmKieExtractor.extract."""
    settings = _settings()
    seen: dict = {}
    original = llm_extractor.LlmKieExtractor.extract

    def spy(self, document, field_hints):
        seen["document"] = document
        seen["field_hints"] = list(field_hints)
        return original(self, document, field_hints)

    with patch.object(
        llm_extractor.LlmKieExtractor, "extract", spy
    ), patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"invoice_number": "INV-1", "total": 500}),
    ):
        result = maybe_llm_extract(
            settings,
            "Invoice INV-1 total 500",
            {"vendor": {"value": None, "status": "not_found"}},
        )

    assert "document" in seen
    assert "field_hints" in seen
    # Hints include existing KIE keys plus defaults.
    assert "vendor" in seen["field_hints"]
    assert "invoice_number" in seen["field_hints"]
    for hint in DEFAULT_FIELD_HINTS:
        assert hint in seen["field_hints"]

    assert result is not None
    assert result["llm"]["status"] == "success"
    assert result["invoice_number"]["value"] == "INV-1"
    # JSON number types survive the extractor round-trip (raw payload merge).
    assert result["total"]["value"] == 500
    assert isinstance(result["total"]["value"], int)


def test_maybe_llm_extract_does_not_use_legacy_gate_extractor():
    """The gate's own LlmKieExtractor class is no longer on the call path."""
    settings = _settings()

    with patch.object(
        llm_gate.LlmKieExtractor,
        "extract",
        side_effect=AssertionError("legacy gate extractor must not be called"),
    ), patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"invoice_number": "INV-9"}),
    ):
        result = maybe_llm_extract(settings, "Invoice INV-9", None)

    assert result is not None
    assert result["llm"]["status"] == "success"
    assert result["invoice_number"]["value"] == "INV-9"


def test_gate_client_exposes_chat_json_bridge():
    """Gate LlmClient implements chat_json on top of chat_completion."""
    settings = _settings()
    client = LlmClient(settings)

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"total": 42, "vendor": None}),
    ) as mock_chat:
        payload = client.chat_json("sys", "usr")

    # Messages are passed positionally: [system, user].
    messages = mock_chat.call_args[0][0]
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == "sys"
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == "usr"

    # Flat body is normalized to the extractor's fields shape...
    assert isinstance(payload.get("fields"), list)
    names = {f["name"] for f in payload["fields"]}
    assert names == {"total", "vendor"}
    # ...but last_payload keeps the original JSON types for the gate merge.
    assert client.last_payload == {"total": 42, "vendor": None}
    assert isinstance(client.last_payload["total"], int)


def test_gate_chat_json_passes_through_fields_payload():
    """A structured {fields: [...]} response is returned unchanged."""
    settings = _settings()
    client = LlmClient(settings)
    structured = {
        "fields": [
            {
                "name": "invoice_number",
                "value": "INV-7",
                "status": "found",
                "evidence_element_id": "e1",
                "page": 1,
                "confidence": 0.9,
            }
        ],
        "usage": {"total_tokens": 10},
    }

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response(structured)
    ):
        payload = client.chat_json("sys", "usr")

    assert payload == structured
    assert client.last_payload == structured


def test_gate_chat_json_invalid_json_raises_llm_error():
    settings = _settings()
    client = LlmClient(settings)
    bad = {"choices": [{"message": {"content": "not-json{"}}]}

    with patch.object(LlmClient, "chat_completion", return_value=bad):
        with pytest.raises(LlmError, match="not valid JSON"):
            client.chat_json("sys", "usr")


def test_gate_chat_json_missing_choices_raises_llm_error():
    settings = _settings()
    client = LlmClient(settings)

    with patch.object(LlmClient, "chat_completion", return_value={}):
        with pytest.raises(LlmError, match="missing expected fields"):
            client.chat_json("sys", "usr")


# ---------------------------------------------------------------------------
# llm_extractor client interface: chat_json preferred, complete as fallback
# ---------------------------------------------------------------------------


class _ChatJsonOnlyClient:
    """Client exposing only chat_json (the real LlmClient interface)."""

    provider = "openai"
    model = "gpt-4o-mini"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def chat_json(self, system: str, user: str) -> dict:
        self.calls.append((system, user))
        return {
            "fields": [
                {
                    "name": "invoice_number",
                    "value": "INV-42",
                    "status": "found",
                    "evidence_element_id": None,
                    "page": None,
                    "confidence": 0.95,
                }
            ]
        }


class _CompleteOnlyClient:
    """Legacy fake exposing only complete() — must still work."""

    provider = "fake"
    model = "fake-model"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> dict:
        self.calls.append((system, user))
        return {"fields": []}


def _text_doc(text: str):
    return llm_gate._TextDocument(text)


def test_extractor_uses_chat_json_when_available():
    client = _ChatJsonOnlyClient()
    extractor = llm_extractor.LlmKieExtractor(client)

    result = extractor.extract(_text_doc("Invoice INV-42"), ["invoice_number"])

    assert len(client.calls) == 1
    system, user = client.calls[0]
    assert "INV-42" in user  # document text in the user turn
    assert "invoice_number" in user  # field hints in the user turn
    assert "invoice_number" in system
    assert result["fields"][0]["value"] == "INV-42"
    assert result["provider"] == "openai"


def test_extractor_falls_back_to_complete_without_chat_json():
    client = _CompleteOnlyClient()
    extractor = llm_extractor.LlmKieExtractor(client)

    result = extractor.extract(_text_doc("Text"), ["field1"])

    assert len(client.calls) == 1
    assert result["fields"] == []


def test_extractor_complete_not_used_when_chat_json_present():
    """If both hooks exist, chat_json wins (complete must not be called)."""

    class BothClient:
        provider = "openai"
        model = "m"

        def chat_json(self, system, user):
            return {"fields": []}

        def complete(self, system, user):
            raise AssertionError("complete() must not be called")

    extractor = llm_extractor.LlmKieExtractor(BothClient())
    result = extractor.extract(_text_doc("Text"), ["f"])
    assert result["fields"] == []


# ---------------------------------------------------------------------------
# End-to-end: gate merge through the extractor path
# ---------------------------------------------------------------------------


def test_gate_merge_through_extractor_path():
    """Rule-based values win; LLM fills gaps; conflict keeps llm_value."""
    settings = _settings()
    existing = {
        "invoice_number": {"value": "INV-001", "status": "found", "source": "rules"},
        "total": {"value": None, "status": "not_found"},
    }
    response = _chat_response(
        {"invoice_number": "INV-999", "total": 500.00, "vendor": "ACME"}
    )

    with patch.object(LlmClient, "chat_completion", return_value=response):
        result = maybe_llm_extract(settings, "Invoice INV-999 total 500.00", existing)

    assert result["invoice_number"]["value"] == "INV-001"
    assert result["invoice_number"]["source"] == "rules"
    assert result["invoice_number"]["llm_value"] == "INV-999"
    assert result["total"]["value"] == 500.00
    assert isinstance(result["total"]["value"], float)
    assert result["total"]["source"] == "llm"
    assert result["vendor"]["value"] == "ACME"
    assert result["llm"]["fields_extracted"] == 3


def test_gate_error_envelope_when_chat_json_fails():
    settings = _settings()

    with patch.object(
        LlmClient, "chat_completion", side_effect=LlmError("boom")
    ):
        result = maybe_llm_extract(settings, "doc text", {"a": {"value": 1}})

    assert result["llm"] == {"status": "error", "error_code": "LLM_UNAVAILABLE"}
    assert result["a"] == {"value": 1}


def test_gate_passes_canonical_document_through_to_extractor():
    """Documents with .pages are not re-wrapped (evidence ids stay real)."""

    class El:
        def __init__(self, eid, text):
            self.id = eid
            self.text = text
            self.page_number = 1

    class Page:
        def __init__(self, elements):
            self.elements = elements

    class Doc:
        def __init__(self, elements):
            self.pages = [Page(elements)]

    doc = Doc([El("e1", "Total $500"), El("e2", "INV-1")])
    settings = _settings()
    seen: dict = {}
    original = llm_extractor.LlmKieExtractor.extract

    def spy(self, document, field_hints):
        seen["document"] = document
        return original(self, document, field_hints)

    with patch.object(
        llm_extractor.LlmKieExtractor, "extract", spy
    ), patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"total": "500"}),
    ):
        result = maybe_llm_extract(settings, doc, None)

    assert seen["document"] is doc  # passed through, not wrapped
    assert result["total"]["value"] == "500"
    # Structured doc → groundedness runs against real element text.
    assert result["total"]["grounded"] is True
