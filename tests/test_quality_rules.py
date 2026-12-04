"""Tests for opendoc_ai.quality.rules (extra quality rules).

Every rule is a pure function over a CanonicalDocument: it must not mutate the
document and must not require any optional heavy dependency.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from opendoc_ai.quality import run_quality_checks
from opendoc_ai.quality.rules import (
    DUPLICATE_TEXT_CODE,
    LOW_CONFIDENCE_CODE,
    READING_ORDER_CODE,
    detect_duplicate_text,
    detect_low_confidence,
    detect_reading_order_ambiguity,
    run_extra_rules,
)
from opendoc_ai.schemas import (
    BBox,
    CanonicalDocument,
    Confidence,
    DocumentMeta,
    Element,
    ElementType,
    Page,
    Processing,
    Provenance,
    Warning,
)


def _element(
    element_id: str,
    text: str = "",
    *,
    page_number: int = 1,
    reading_order: int = 0,
    element_type: ElementType = ElementType.paragraph,
    bbox: BBox | None = None,
    confidence: float | None = None,
) -> Element:
    return Element(
        id=element_id,
        type=element_type,
        text=text,
        reading_order=reading_order,
        bbox=bbox or BBox(x0=0.0, y0=0.0, x1=0.5, y1=0.1),
        confidence=Confidence(value=confidence) if confidence is not None else None,
        provenance=Provenance(engine="test", page_number=page_number),
    )


def _doc(*pages: list[Element]) -> CanonicalDocument:
    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id="doc_1",
            source_name="a.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=len(pages),
        ),
        processing=Processing(
            processing_run_id="run_1",
            engine="test",
            engine_version="0.1.0",
            started_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
            completed_at=datetime(2026, 12, 4, 0, 0, 1, tzinfo=timezone.utc),
        ),
        pages=[
            Page(page_number=index + 1, width=595, height=842, elements=elements)
            for index, elements in enumerate(pages)
        ],
    )


# ---------------------------------------------------------------------------
# detect_duplicate_text
# ---------------------------------------------------------------------------


def test_duplicate_paragraph_is_flagged() -> None:
    repeated = "Hợp đồng này được lập thành hai bản có giá trị pháp lý như nhau."
    doc = _doc(
        [
            _element("e1", repeated, reading_order=0),
            _element(
                "e2",
                repeated.upper(),  # case change only -> still a near-duplicate
                reading_order=1,
            ),
        ]
    )

    warnings = detect_duplicate_text(doc)

    assert len(warnings) == 1
    assert warnings[0].code == DUPLICATE_TEXT_CODE
    assert "e1" in warnings[0].message and "e2" in warnings[0].message
    assert warnings[0].page_number == 1


def test_duplicate_detection_matches_across_pages() -> None:
    shared = "Điều khoản bảo mật áp dụng cho toàn bộ người dùng của dịch vụ."
    doc = _doc(
        [_element("e1", shared, page_number=1)],
        [_element("e2", shared, page_number=2)],
    )

    warnings = detect_duplicate_text(doc)

    assert len(warnings) == 1
    assert "trang 1 và trang 2" in warnings[0].message
    assert warnings[0].page_number is None


def test_unique_document_is_not_flagged() -> None:
    doc = _doc(
        [
            _element("e1", "Đoạn mở đầu giới thiệu tổng quan về tài liệu.", reading_order=0),
            _element(
                "e2",
                "Chương tiếp theo mô tả phương pháp xử lý dữ liệu đầu vào.",
                reading_order=1,
            ),
            _element(
                "e3",
                "Phần kết luận tóm tắt các kết quả đã đạt được.",
                reading_order=2,
            ),
        ]
    )

    assert detect_duplicate_text(doc) == []


# ---------------------------------------------------------------------------
# detect_reading_order_ambiguity
# ---------------------------------------------------------------------------


def test_same_reading_order_overlapping_boxes_is_ambiguous() -> None:
    box = BBox(x0=0.1, y0=0.2, x1=0.9, y1=0.4)
    doc = _doc(
        [
            _element("e1", "Cột trái", reading_order=3, bbox=box),
            _element("e2", "Cột phải", reading_order=3, bbox=box),
        ]
    )

    warnings = detect_reading_order_ambiguity(doc)

    assert len(warnings) == 1
    assert warnings[0].code == READING_ORDER_CODE
    assert warnings[0].page_number == 1


def test_disjoint_boxes_with_clear_order_are_not_ambiguous() -> None:
    doc = _doc(
        [
            _element(
                "e1",
                "Đoạn trên",
                reading_order=0,
                bbox=BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.2),
            ),
            _element(
                "e2",
                "Đoạn dưới",
                reading_order=1,
                bbox=BBox(x0=0.1, y0=0.5, x1=0.9, y1=0.6),
            ),
        ]
    )

    assert detect_reading_order_ambiguity(doc) == []


# ---------------------------------------------------------------------------
# detect_low_confidence
# ---------------------------------------------------------------------------


def test_low_confidence_element_is_flagged() -> None:
    doc = _doc(
        [
            _element("e1", "Văn bản rõ ràng", reading_order=0, confidence=0.95),
            _element("e2", "Văn bản mờ nhòe", reading_order=1, confidence=0.3),
        ]
    )

    warnings = detect_low_confidence(doc, threshold=0.5)

    assert len(warnings) == 1
    assert warnings[0].code == LOW_CONFIDENCE_CODE
    assert "e2" in warnings[0].message
    assert warnings[0].page_number == 1


def test_missing_confidence_is_not_flagged() -> None:
    doc = _doc([_element("e1", "Native text", confidence=None)])

    assert detect_low_confidence(doc) == []


# ---------------------------------------------------------------------------
# run_extra_rules + integration with the quality report
# ---------------------------------------------------------------------------


def test_run_extra_rules_aggregates_and_dedupes() -> None:
    repeated = "Nội dung này bị lặp lại ở nhiều vị trí trong cùng tài liệu."
    doc = _doc(
        [
            _element("e1", repeated, reading_order=0, confidence=0.2),
            _element("e2", repeated, reading_order=1, confidence=0.2),
        ]
    )

    warnings = run_extra_rules(doc)

    codes = {w.code for w in warnings}
    assert DUPLICATE_TEXT_CODE in codes
    assert LOW_CONFIDENCE_CODE in codes
    # No exact duplicate warning objects survive the aggregation.
    keys = [(w.code, w.message, w.page_number) for w in warnings]
    assert len(keys) == len(set(keys))


def test_run_extra_rules_does_not_mutate_document() -> None:
    repeated = "Một đoạn văn bản đủ dài để được xét trùng lặp."
    doc = _doc(
        [
            _element("e1", repeated, reading_order=0),
            _element("e2", repeated, reading_order=1),
        ]
    )
    before = doc.model_dump()

    run_extra_rules(doc)

    assert doc.model_dump() == before
    assert doc.warnings == []


def test_extra_warnings_drive_review_status() -> None:
    doc = _doc([_element("e1", "Nội dung", reading_order=0, confidence=0.1)])
    doc.warnings = list(run_extra_rules(doc))

    report = run_quality_checks(doc)

    assert report.status == "review_required"
    assert any(w.code == LOW_CONFIDENCE_CODE for w in report.warnings)


def test_warning_is_schema_warning() -> None:
    doc = _doc([_element("e1", "abc", confidence=0.1)])
    warnings = run_extra_rules(doc)
    assert warnings
    assert all(isinstance(w, Warning) for w in warnings)
