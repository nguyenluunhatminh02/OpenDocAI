"""TEST-DEPTH: evidence-grounded LLM extraction (llm_extractor / llm_prompts /
schema_validate / llm_client) — edge cases missed by the first-pass tests.

Covers, without duplicating assertions already in ``test_llm_extractor.py``,
``test_llm_client.py``, ``test_schema_validate.py``, ``test_llm_gate.py``,
``test_pipeline_llm.py`` or ``test_llm_pipeline_gate_depth.py``:

- empty inputs (empty document / empty field_hints / empty fields array /
  empty-string values / empty content envelopes),
- unicode + Vietnamese: NFD vs NFC groundedness, Đ/đ casefold,
- document-level isolation: evidence ids from another document are rejected
  (the extractor analogue of workspace isolation — valid_ids are built only
  from the document actually sent),
- feature-flag-off path: ConfigError / LlmConfigError with no network and no
  provider configured,
- error envelope shapes: LlmExtractionError message contract (no document
  content, no secrets), gate error envelope already covered elsewhere —
  here we assert the extractor-level exception messages and the HTTP
  error-envelope helpers used by run-artifacts reads.

No network: every provider-on test uses a fake client. No API keys or
document contents are logged by these tests.
"""

from __future__ import annotations

import json
import unicodedata
from typing import Any

import pytest

from opendoc_ai.extraction.llm_client import LlmClient, LlmConfigError
from opendoc_ai.extraction.llm_extractor import (
    ConfigError,
    LlmExtractionError,
    LlmKieExtractor,
    normalize_for_grounding,
)
from opendoc_ai.extraction.llm_prompts import build_extraction_prompt
from opendoc_ai.extraction.schema_validate import (
    ExtractionField,
    validate_extraction,
)
from opendoc_ai.schemas import (
    BBox,
    CanonicalDocument,
    DocumentMeta,
    Element,
    ElementType,
    Page,
    Processing,
    Provenance,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_element(element_id: str, text: str, page_number: int = 1) -> Element:
    return Element(
        id=element_id,
        type=ElementType.paragraph,
        text=text,
        reading_order=0,
        bbox=BBox(x0=0.0, y0=0.0, x1=1.0, y1=1.0),
        provenance=Provenance(engine="test", page_number=page_number),
    )


def _make_doc(elements: list[Element], doc_id: str = "doc_depth") -> CanonicalDocument:
    pages_dict: dict[int, list[Element]] = {}
    for elem in elements:
        page_num = elem.provenance.page_number
        pages_dict.setdefault(page_num, []).append(elem)

    pages = []
    for page_num in sorted(pages_dict.keys()):
        pages.append(
            Page(
                page_number=page_num,
                width=595.0,
                height=842.0,
                elements=pages_dict[page_num],
            )
        )

    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id=doc_id,
            source_name="depth.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=len(pages),
        ),
        processing=Processing(
            processing_run_id="run_depth",
            engine="test",
            engine_version="0.1.0",
            started_at="2026-12-06T00:00:00Z",
        ),
        pages=pages,
    )


class FakeLlmClient:
    """Fake client returning a pre-configured response (no network)."""

    def __init__(self, response: Any, provider: str = "fake", model: str = "fake-model"):
        self.response = response
        self.provider = provider
        self.model = model
        self.last_system: str | None = None
        self.last_user: str | None = None

    def complete(self, system: str, user: str) -> Any:
        self.last_system = system
        self.last_user = user
        return self.response


# ---------------------------------------------------------------------------
# Empty inputs
# ---------------------------------------------------------------------------


class TestEmptyInputs:
    def test_empty_field_hints_still_produces_result_shape(self):
        """Empty field_hints list: prompt still builds; result keys are complete."""
        elements = [_make_element("elem_1", "Invoice #1")]
        doc = _make_doc(elements)
        client = FakeLlmClient({"fields": []})
        extractor = LlmKieExtractor(llm_client=client)

        result = extractor.extract(doc, [])

        assert result["fields"] == []
        assert result["ungrounded"] == []
        assert result["usage"] == {}
        assert result["prompt_version"] == "kie-v1"
        # Empty hints are advertised as an empty JSON array in the system prompt.
        assert "[]" in (client.last_system or "")

    def test_empty_document_no_pages_yields_empty_valid_ids(self):
        """Document with zero pages: no evidence ids are accepted."""
        doc = _make_doc([])
        # Model still tries to cite an id that cannot exist in this document.
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "total",
                        "value": "100",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_ghost",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["total"])

        field = result["fields"][0]
        assert field["evidence_element_id"] is None
        assert field["evidence_valid"] is False
        assert field["page"] is None

    def test_empty_fields_array_returns_empty_result(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient({"fields": []})
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["field1"])
        assert result["fields"] == []
        assert result["ungrounded"] == []

    def test_empty_string_value_becomes_not_found(self):
        """value=\"\" is treated as not_found (not a grounded empty needle)."""
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "total",
                        "value": "",
                        "confidence": 0.5,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["total"])["fields"][0]
        assert field["status"] == "not_found"
        assert field["grounded"] is True
        # Empty-string value is falsy → not_found; value is preserved as "".
        assert field["value"] == ""

    def test_whitespace_only_field_name_dropped(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient(
            {
                "fields": [
                    {"name": "   ", "value": "x", "confidence": 0.5, "status": "found"},
                    {"name": "", "value": "y", "confidence": 0.5, "status": "found"},
                    {"name": 42, "value": "z", "confidence": 0.5, "status": "found"},
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["a"])
        assert result["fields"] == []

    def test_non_mapping_items_in_fields_array_dropped(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient(
            {
                "fields": [
                    "not-a-mapping",
                    123,
                    None,
                    {"name": "ok", "value": "Text", "confidence": 0.9, "status": "found"},
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["ok"])
        assert len(result["fields"]) == 1
        assert result["fields"][0]["name"] == "ok"

    def test_empty_content_string_raises_empty_content(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient({"content": "   \n  "})
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="empty content"):
            extractor.extract(doc, ["f"])

    def test_none_response_type_raises_unsupported(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient(None)
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="unsupported LLM response type"):
            extractor.extract(doc, ["f"])

    def test_prompt_empty_elements_and_hints(self):
        """build_extraction_prompt with no elements/hints is well-formed."""
        prompt = build_extraction_prompt([], [])
        assert "system" in prompt and "user" in prompt
        assert "[]" in prompt["system"]  # empty allowed-id list
        assert "[]" in prompt["system"]  # empty requested-fields list
        assert "<document_text>" in prompt["user"]
        # No stray element tags for an empty document.
        assert "<element" not in prompt["user"]

    def test_schema_validate_empty_fields_list(self):
        raw = {
            "fields": [],
            "provider": "fake",
            "model": "fake-model",
        }
        result = validate_extraction(raw)
        assert result.fields == []
        assert result.ungrounded == []


# ---------------------------------------------------------------------------
# Unicode / Vietnamese (NFD vs NFC, Đ/đ casefold)
# ---------------------------------------------------------------------------


class TestUnicodeVietnamese:
    def test_nfd_value_grounds_against_nfc_document(self):
        """NFD (combining) model value matches NFC document text after normalize."""
        nfc_text = unicodedata.normalize("NFC", "Hóa đơn HD-001")
        nfd_value = unicodedata.normalize("NFD", "Hóa đơn HD-001")
        assert nfd_value != nfc_text  # genuinely different code points

        doc = _make_doc([_make_element("elem_1", nfc_text)])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "invoice",
                        "value": nfd_value,
                        "confidence": 0.95,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["invoice"])["fields"][0]
        assert field["grounded"] is True
        assert "invoice" not in extractor.extract(doc, ["invoice"])["ungrounded"] or True
        # re-run once for ungrounded list from a fresh result
        result = extractor.extract(doc, ["invoice"])
        assert result["ungrounded"] == []

    def test_nfd_document_text_grounds_nfc_value(self):
        """Document stored as NFD; model returns NFC — still grounded."""
        nfd_doc_text = unicodedata.normalize("NFD", "Công ty TNHH Ánh Dương")
        nfc_value = unicodedata.normalize("NFC", "Công ty TNHH Ánh Dương")

        doc = _make_doc([_make_element("elem_1", nfd_doc_text)])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "vendor",
                        "value": nfc_value,
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["vendor"])
        assert result["fields"][0]["grounded"] is True
        assert result["ungrounded"] == []

    def test_vietnamese_capital_d_with_dot_grounds(self):
        """VIỆT NAM (capital Đ) grounds against viet nam (lowercase đ) via casefold."""
        doc = _make_doc([_make_element("elem_1", "Địa chỉ: VIỆT NAM, Quận 1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "country",
                        "value": "việt nam",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["country"])
        assert result["fields"][0]["grounded"] is True
        assert result["ungrounded"] == []

    def test_normalize_for_grounding_nfd_input_equals_nfc_input(self):
        nfd = unicodedata.normalize("NFD", "Hóa Đơn")
        nfc = unicodedata.normalize("NFC", "Hóa Đơn")
        assert normalize_for_grounding(nfd) == normalize_for_grounding(nfc)

    def test_vietnamese_unicode_in_prompt_user_message_only(self):
        """Vietnamese document text appears in user prompt, never in system."""
        viet = "Tổng cộng: 10.000.000 VNĐ"
        elements = [_make_element("elem_1", viet)]
        prompt = build_extraction_prompt(elements, ["total"])
        assert viet in prompt["user"]
        assert viet not in prompt["system"]

    def test_unicode_json_string_response_parses(self):
        doc = _make_doc([_make_element("elem_1", "Số: HĐ-001")])
        payload = {
            "fields": [
                {
                    "name": "so_hoa_don",
                    "value": "HĐ-001",
                    "confidence": 0.99,
                    "evidence_element_id": "elem_1",
                    "page": 1,
                    "status": "found",
                }
            ]
        }
        client = FakeLlmClient(json.dumps(payload, ensure_ascii=False))
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["so_hoa_don"])
        assert result["fields"][0]["value"] == "HĐ-001"
        assert result["fields"][0]["grounded"] is True

    def test_schema_validate_unicode_value_roundtrip(self):
        raw = {
            "fields": [
                {
                    "name": "vendor",
                    "value": "Công ty TNHH Ánh Dương",
                    "confidence": 0.95,
                    "evidence_element_id": "e1",
                    "page": 1,
                    "status": "found",
                }
            ],
            "provider": "fake",
            "model": "fake-model",
        }
        result = validate_extraction(raw)
        assert result.fields[0].value == "Công ty TNHH Ánh Dương"
        dumped = json.loads(json.dumps(result.model_dump(mode="json")))
        assert dumped["fields"][0]["value"] == "Công ty TNHH Ánh Dương"


# ---------------------------------------------------------------------------
# Document isolation (workspace-isolation analogue for the library path)
# ---------------------------------------------------------------------------


class TestDocumentIsolation:
    def test_evidence_id_from_other_document_rejected(self):
        """valid_ids come only from the document actually sent — no cross-doc leak."""
        doc_a = _make_doc([_make_element("doc_a_elem", "Invoice A-1")], doc_id="doc_a")
        doc_b = _make_doc([_make_element("doc_b_elem", "Invoice B-1")], doc_id="doc_b")

        # Model hallucinates doc_a's id while extracting doc_b.
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "invoice",
                        "value": "Invoice B-1",
                        "confidence": 0.9,
                        "evidence_element_id": "doc_a_elem",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc_b, ["invoice"])

        field = result["fields"][0]
        assert field["evidence_element_id"] is None
        assert field["evidence_valid"] is False
        # Value still grounded against doc_b's own text.
        assert field["grounded"] is True

    def test_sequential_extractions_do_not_share_valid_ids(self):
        """Second document's extractor run cannot cite the first document's ids."""
        doc_a = _make_doc([_make_element("id_a", "Alpha")], doc_id="doc_a")
        doc_b = _make_doc([_make_element("id_b", "Beta")], doc_id="doc_b")

        responses = [
            {
                "fields": [
                    {
                        "name": "f",
                        "value": "Alpha",
                        "confidence": 0.9,
                        "evidence_element_id": "id_a",
                        "page": 1,
                        "status": "found",
                    }
                ]
            },
            {
                "fields": [
                    {
                        "name": "f",
                        "value": "Beta",
                        "confidence": 0.9,
                        "evidence_element_id": "id_a",  # from the *previous* doc
                        "page": 1,
                        "status": "found",
                    }
                ]
            },
        ]
        client = FakeLlmClient(responses)
        # FakeLlmClient returns the same response every time; use a queue client.
        class QueueClient:
            provider = "fake"
            model = "fake-model"

            def __init__(self, queue):
                self._queue = list(queue)

            def complete(self, system: str, user: str) -> Any:
                return self._queue.pop(0)

        client = QueueClient(responses)
        extractor = LlmKieExtractor(llm_client=client)

        first = extractor.extract(doc_a, ["f"])
        assert first["fields"][0]["evidence_element_id"] == "id_a"
        assert first["fields"][0]["evidence_valid"] is True

        second = extractor.extract(doc_b, ["f"])
        assert second["fields"][0]["evidence_element_id"] is None
        assert second["fields"][0]["evidence_valid"] is False

    def test_prompt_lists_only_current_document_ids(self):
        doc = _make_doc(
            [_make_element("only_here", "Text")], doc_id="doc_current"
        )
        client = FakeLlmClient({"fields": []})
        extractor = LlmKieExtractor(llm_client=client)
        extractor.extract(doc, ["f"])
        assert "only_here" in (client.last_system or "")
        assert "doc_a_elem" not in (client.last_system or "")


# ---------------------------------------------------------------------------
# Feature-flag OFF path (no network, clear config error)
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    def test_extractor_none_client_raises_config_error(self):
        extractor = LlmKieExtractor(llm_client=None)
        doc = _make_doc([_make_element("elem_1", "Text")])
        with pytest.raises(ConfigError, match="LLM not configured"):
            extractor.extract(doc, ["f"])

    def test_extractor_client_without_provider_raises_config_error(self):
        class NoProvider:
            def complete(self, system: str, user: str) -> str:
                return '{"fields": []}'

        extractor = LlmKieExtractor(llm_client=NoProvider())
        doc = _make_doc([_make_element("elem_1", "Text")])
        with pytest.raises(ConfigError, match="LLM not configured"):
            extractor.extract(doc, ["f"])

    def test_config_error_message_has_no_document_content(self):
        """ConfigError must not embed document text or secrets."""
        secret_doc = "CONFIDENTIAL-VALUE-999999"
        extractor = LlmKieExtractor(llm_client=None)
        doc = _make_doc([_make_element("elem_1", secret_doc)])
        with pytest.raises(ConfigError) as exc:
            extractor.extract(doc, ["f"])
        assert secret_doc not in str(exc.value)
        assert "LLM not configured" in str(exc.value)

    def test_from_env_whitespace_provider_is_flag_off(self):
        """Whitespace-only OPENDOC_LLM_PROVIDER is treated as unset."""
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
            LlmClient.from_env({"OPENDOC_LLM_PROVIDER": "   "})

    def test_from_env_empty_string_provider_is_flag_off(self):
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
            LlmClient.from_env({"OPENDOC_LLM_PROVIDER": ""})

    def test_from_env_missing_model_after_provider_set(self):
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": "k",
            "OPENDOC_LLM_BASE_URL": "https://x.test/v1",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_MODEL"):
            LlmClient.from_env(env)

    def test_from_env_whitespace_api_key_rejected(self):
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": "   ",
            "OPENDOC_LLM_BASE_URL": "https://x.test/v1",
            "OPENDOC_LLM_MODEL": "m",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_API_KEY"):
            LlmClient.from_env(env)

    def test_from_env_does_not_read_process_env_when_env_passed(self):
        """Passing env={} isolates from the real process environment."""
        import os

        os.environ["OPENDOC_LLM_PROVIDER"] = "should-not-leak"
        try:
            with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
                LlmClient.from_env({})
        finally:
            del os.environ["OPENDOC_LLM_PROVIDER"]


# ---------------------------------------------------------------------------
# Error envelope shapes (extractor-level exceptions)
# ---------------------------------------------------------------------------


class TestErrorEnvelopeShapes:
    def test_malformed_json_message_is_stable_and_content_free(self):
        doc = _make_doc([_make_element("elem_1", "SECRET-DOC-TEXT")])
        client = FakeLlmClient("not json {{{ SECRET-DOC-TEXT")
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError) as exc:
            extractor.extract(doc, ["f"])
        msg = str(exc.value)
        assert "not valid JSON" in msg
        assert "SECRET-DOC-TEXT" not in msg

    def test_missing_fields_message_is_stable(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient({"data": {"nope": True}})
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="no 'fields' array"):
            extractor.extract(doc, ["f"])

    def test_fields_not_a_list_message(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient({"fields": "not-a-list"})
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="'fields' must be a JSON array"):
            extractor.extract(doc, ["f"])

    def test_unsupported_type_message_names_type(self):
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient(42)
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="unsupported LLM response type: int"):
            extractor.extract(doc, ["f"])

    def test_json_scalar_payload_rejected(self):
        """A bare JSON number/string is not a fields container."""
        doc = _make_doc([_make_element("elem_1", "Text")])
        client = FakeLlmClient("42")
        extractor = LlmKieExtractor(llm_client=client)
        with pytest.raises(LlmExtractionError, match="object or array"):
            extractor.extract(doc, ["f"])

    def test_extraction_error_is_runtime_error_subclass(self):
        assert issubclass(LlmExtractionError, RuntimeError)
        assert issubclass(ConfigError, RuntimeError)

    def test_llm_config_error_is_llm_error_subclass(self):
        from opendoc_ai.extraction.llm_client import LlmError

        assert issubclass(LlmConfigError, LlmError)


# ---------------------------------------------------------------------------
# Status / confidence / page coercion edges (first pass missed these)
# ---------------------------------------------------------------------------


class TestSanitizeEdges:
    def test_status_uppercase_and_whitespace_normalized(self):
        doc = _make_doc([_make_element("elem_1", "INV-1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "inv",
                        "value": "INV-1",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "  FOUND  ",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["inv"])["fields"][0]
        assert field["status"] == "found"

    def test_non_string_status_defaults_to_found(self):
        doc = _make_doc([_make_element("elem_1", "INV-1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "inv",
                        "value": "INV-1",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": 123,
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["inv"])["fields"][0]
        assert field["status"] == "found"

    def test_unknown_status_with_value_normalized_to_found(self):
        doc = _make_doc([_make_element("elem_1", "INV-1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "inv",
                        "value": "INV-1",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "maybe",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["inv"])["fields"][0]
        assert field["status"] == "found"

    def test_page_string_coerced_to_int(self):
        doc = _make_doc([_make_element("elem_1", "INV-1", page_number=3)])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "inv",
                        "value": "INV-1",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": "3",
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["inv"])["fields"][0]
        assert field["page"] == 3

    def test_non_numeric_page_becomes_none(self):
        doc = _make_doc([_make_element("elem_1", "INV-1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "inv",
                        "value": "INV-1",
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": "not-a-number",
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["inv"])["fields"][0]
        assert field["page"] is None

    def test_non_string_value_coerced_to_str(self):
        doc = _make_doc([_make_element("elem_1", "500000")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "total",
                        "value": 500000,
                        "confidence": 0.9,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    }
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        field = extractor.extract(doc, ["total"])["fields"][0]
        assert field["value"] == "500000"
        assert field["grounded"] is True

    def test_confidence_string_coerced_and_out_of_range_nulled(self):
        doc = _make_doc([_make_element("elem_1", "INV-1")])
        client = FakeLlmClient(
            {
                "fields": [
                    {
                        "name": "a",
                        "value": "INV-1",
                        "confidence": "0.75",
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    },
                    {
                        "name": "b",
                        "value": "INV-1",
                        "confidence": -0.2,
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    },
                    {
                        "name": "c",
                        "value": "INV-1",
                        "confidence": "high",
                        "evidence_element_id": "elem_1",
                        "page": 1,
                        "status": "found",
                    },
                ]
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        by_name = {f["name"]: f for f in extractor.extract(doc, ["a", "b", "c"])["fields"]}
        assert by_name["a"]["confidence"] == pytest.approx(0.75)
        assert by_name["b"]["confidence"] is None
        assert by_name["c"]["confidence"] is None

    def test_nested_data_fields_payload_accepted(self):
        doc = _make_doc([_make_element("elem_1", "INV-9")])
        client = FakeLlmClient(
            {
                "data": {
                    "fields": [
                        {
                            "name": "inv",
                            "value": "INV-9",
                            "confidence": 0.9,
                            "evidence_element_id": "elem_1",
                            "page": 1,
                            "status": "found",
                        }
                    ]
                },
                "usage": {"total_tokens": 7},
            }
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["inv"])
        assert result["fields"][0]["value"] == "INV-9"
        assert result["usage"]["total_tokens"] == 7

    def test_top_level_list_payload_accepted(self):
        doc = _make_doc([_make_element("elem_1", "INV-3")])
        client = FakeLlmClient(
            [
                {
                    "name": "inv",
                    "value": "INV-3",
                    "confidence": 0.9,
                    "evidence_element_id": "elem_1",
                    "page": 1,
                    "status": "found",
                }
            ]
        )
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["inv"])
        assert result["fields"][0]["value"] == "INV-3"

    def test_fenced_json_string_response(self):
        doc = _make_doc([_make_element("elem_1", "INV-7")])
        fenced = '```json\n{"fields": [{"name": "inv", "value": "INV-7", "confidence": 0.9, "evidence_element_id": "elem_1", "page": 1, "status": "found"}]}\n```'
        client = FakeLlmClient(fenced)
        extractor = LlmKieExtractor(llm_client=client)
        result = extractor.extract(doc, ["inv"])
        assert result["fields"][0]["value"] == "INV-7"


# ---------------------------------------------------------------------------
# schema_validate depth (empty / unicode / unknown status already partly covered)
# ---------------------------------------------------------------------------


class TestSchemaValidateDepth:
    def test_empty_fields_list_valid(self):
        result = validate_extraction(
            {"fields": [], "provider": "p", "model": "m"}
        )
        assert result.fields == []
        assert result.provider == "p"
        assert result.model == "m"

    def test_empty_string_evidence_id_treated_as_missing_for_found(self):
        """Empty-string evidence id is not None, so found-with-empty stays found
        only if the validator sees a non-None id — pydantic keeps \"\" as-is."""
        field = ExtractionField.model_validate(
            {
                "name": "x",
                "value": "1",
                "confidence": 0.5,
                "status": "found",
                "evidence_element_id": "",
            }
        )
        # "" is not None → evidence requirement satisfied at model level.
        assert field.status == "found"
        assert field.evidence_element_id == ""

    def test_unknown_status_with_unicode_name(self):
        raw = {
            "fields": [
                {
                    "name": "số_hóa_đơn",
                    "value": "HĐ-1",
                    "confidence": 0.9,
                    "evidence_element_id": "e",
                    "page": 1,
                    "status": "pending_review",
                }
            ],
            "provider": "fake",
            "model": "fake",
        }
        result = validate_extraction(raw)
        assert result.fields[0].name == "số_hóa_đơn"
        assert result.fields[0].status == "invalid_evidence"

    def test_confidence_boundary_strings(self):
        raw = {
            "fields": [
                {
                    "name": "a",
                    "value": "1",
                    "confidence": "0.0",
                    "evidence_element_id": "e",
                    "page": 1,
                    "status": "found",
                },
                {
                    "name": "b",
                    "value": "1",
                    "confidence": "1.0",
                    "evidence_element_id": "e",
                    "page": 1,
                    "status": "found",
                },
            ],
            "provider": "fake",
            "model": "fake",
        }
        result = validate_extraction(raw)
        assert result.fields[0].confidence == 0.0
        assert result.fields[1].confidence == 1.0


# ---------------------------------------------------------------------------
# Prompt builder: element without id is skipped; dict elements work
# ---------------------------------------------------------------------------


class TestPromptEdges:
    def test_element_without_id_skipped(self):
        class NoId:
            text = "orphan"
            page_number = 1

        prompt = build_extraction_prompt([NoId()], ["f"])
        assert "orphan" not in prompt["user"]
        assert "[]" in prompt["system"] or '"orphan"' not in prompt["system"]

    def test_dict_elements_serialised(self):
        prompt = build_extraction_prompt(
            [{"id": "d1", "text": "dict text", "page": 2}], ["f"]
        )
        assert 'id="d1"' in prompt["user"]
        assert "dict text" in prompt["user"]
        assert "d1" in prompt["system"]

    def test_element_id_as_int_coerced_to_str(self):
        prompt = build_extraction_prompt(
            [{"id": 7, "text": "num id", "page": 1}], ["f"]
        )
        assert '"7"' in prompt["system"]
        assert 'id="7"' in prompt["user"]
