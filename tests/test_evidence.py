"""Tests for evidence linking module."""

from __future__ import annotations

import pytest

from opendoc_ai.extraction.evidence import (
    EvidenceRef,
    link_value_to_element,
    normalize_for_match,
    resolve_evidence,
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


def _make_element(
    element_id: str, text: str, page_number: int = 1
) -> Element:
    return Element(
        id=element_id,
        type=ElementType.paragraph,
        text=text,
        reading_order=0,
        bbox=BBox(x0=0.0, y0=0.0, x1=1.0, y1=1.0),
        provenance=Provenance(engine="test", page_number=page_number),
    )


def _make_doc_with_element(element: Element) -> CanonicalDocument:
    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id="doc_test",
            source_name="test.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=1,
        ),
        processing=Processing(
            processing_run_id="run_test",
            engine="test",
            engine_version="0.1.0",
            started_at="2026-12-04T00:00:00Z",
        ),
        pages=[
            Page(
                page_number=element.provenance.page_number,
                width=595.0,
                height=842.0,
                elements=[element],
            )
        ],
    )


def test_link_value_found_returns_ref_with_correct_span():
    """Value found in element text -> EvidenceRef with correct char_span."""
    element = _make_element("elem_001", "Hợp đồng số: HD-2026-001")
    value = "HD-2026-001"

    ref = link_value_to_element(value, element)

    assert ref is not None
    assert isinstance(ref, EvidenceRef)
    assert ref.page_number == 1
    assert ref.element_id == "elem_001"
    assert ref.char_span is not None
    start, end = ref.char_span
    assert start >= 0
    assert end > start
    # The span should cover the value in the original text
    assert element.text[start:end] == value


def test_link_value_absent_returns_none():
    """Value not found in element text -> None."""
    element = _make_element("elem_002", "Ngày tháng: 04/12/2026")
    value = "không tồn tại"

    ref = link_value_to_element(value, element)

    assert ref is None


def test_link_value_empty_returns_none():
    """Empty value -> None."""
    element = _make_element("elem_003", "Some text")
    assert link_value_to_element("", element) is None
    assert link_value_to_element("   ", element) is None


def test_link_value_element_empty_text_returns_none():
    """Element with no text -> None."""
    element = _make_element("elem_004", "")
    assert link_value_to_element("value", element) is None


def test_resolve_evidence_returns_element():
    """resolve_evidence finds the element in the document."""
    element = _make_element("elem_005", "Tổng cộng: 1.000.000 VND", page_number=2)
    doc = _make_doc_with_element(element)
    ref = EvidenceRef(page_number=2, element_id="elem_005", char_span=(0, 10))

    resolved = resolve_evidence(doc, ref)

    assert resolved is not None
    assert resolved.id == "elem_005"
    assert resolved.text == "Tổng cộng: 1.000.000 VND"


def test_resolve_evidence_missing_page_returns_none():
    """resolve_evidence with wrong page number -> None."""
    element = _make_element("elem_006", "Text", page_number=1)
    doc = _make_doc_with_element(element)
    ref = EvidenceRef(page_number=99, element_id="elem_006", char_span=(0, 4))

    resolved = resolve_evidence(doc, ref)

    assert resolved is None


def test_resolve_evidence_missing_element_returns_none():
    """resolve_evidence with wrong element_id -> None."""
    element = _make_element("elem_007", "Text", page_number=1)
    doc = _make_doc_with_element(element)
    ref = EvidenceRef(page_number=1, element_id="wrong_id", char_span=(0, 4))

    resolved = resolve_evidence(doc, ref)

    assert resolved is None


def test_link_value_with_accent_folding():
    """Normalization handles Vietnamese diacritics."""
    element = _make_element("elem_008", "Tổng số tiền: 500.000 đồng")
    # Search without accents
    value = "Tong so tien"

    ref = link_value_to_element(value, element)

    assert ref is not None
    start, end = ref.char_span
    # The span should cover the matched region
    assert start >= 0
    assert end > start


def test_normalize_for_match_deterministic():
    """normalize_for_match is deterministic and accent-insensitive."""
    assert normalize_for_match("Tổng") == normalize_for_match("Tong")
    assert normalize_for_match("  multiple   spaces  ") == "multiple spaces"
    assert normalize_for_match("UPPER") == normalize_for_match("upper")


def test_link_value_with_whitespace_normalization():
    """Matching works across whitespace differences."""
    element = _make_element("elem_009", "Mã    số:   ABC-123")
    value = "Mã số: ABC-123"

    ref = link_value_to_element(value, element)

    assert ref is not None
    start, end = ref.char_span
    assert start >= 0
    assert end > start
