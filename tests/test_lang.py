"""Tests for the cheap language detector (opendoc_ai.lang.detect)."""

from __future__ import annotations

import pytest

from opendoc_ai.lang.detect import detect_language, detect_language_per_page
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
from datetime import datetime, timezone

VI_SENTENCE = (
    "Tài liệu này được xử lý tự động bởi hệ thống trí tuệ nhân tạo "
    "và kết quả sẽ được gửi cho người dùng."
)
EN_SENTENCE = (
    "This document is processed automatically by the document intelligence "
    "system and the results will be sent to the user."
)


def test_vietnamese_sentence_is_vi():
    result = detect_language(VI_SENTENCE)
    assert result["code"] == "vi"
    assert 0.0 <= result["confidence"] <= 1.0
    # Diacritics must be present and drive the decision.
    assert result["signals"]["diacritic_ratio"] > 0
    assert result["signals"]["vi_score"] > result["signals"]["en_score"]


def test_english_sentence_is_en():
    result = detect_language(EN_SENTENCE)
    assert result["code"] == "en"
    assert result["signals"]["vi_score"] < result["signals"]["en_score"]
    assert result["signals"]["vi_stopword_hits"] <= result["signals"]["en_stopword_hits"]


@pytest.mark.parametrize("text", ["", "   ", None, "12345 67890 ---"])
def test_empty_or_non_letter_text_is_unknown(text):
    result = detect_language(text)
    assert result["code"] == "unknown"
    assert result["confidence"] <= 0.3


def test_short_input_stays_uncertain():
    """A two-letter token must not be asserted as a language with confidence."""
    result = detect_language("ok")
    assert result["code"] == "unknown"
    assert result["confidence"] < 0.5


def test_non_latin_text_is_unknown():
    result = detect_language("これは日本語の文書です。")
    assert result["code"] == "unknown"
    assert result["signals"]["latin_ratio"] < 0.5


def test_confidence_is_bounded_and_never_certain():
    for text in (VI_SENTENCE, EN_SENTENCE):
        result = detect_language(text)
        assert 0.0 <= result["confidence"] <= 0.99
        # Honest detector: never returns certainty.
        assert result["confidence"] < 1.0


def _doc_with_pages() -> CanonicalDocument:
    def page(number: int, text: str) -> Page:
        return Page(
            page_number=number,
            width=612.0,
            height=792.0,
            elements=[
                Element(
                    id=f"p{number}_e0",
                    type=ElementType.paragraph,
                    text=text,
                    reading_order=0,
                    bbox=BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.2),
                    provenance=Provenance(engine="test", page_number=number),
                )
            ],
        )

    return CanonicalDocument(
        document=DocumentMeta(
            id="doc_test",
            source_name="test.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=3,
        ),
        processing=Processing(
            processing_run_id="run_test",
            engine="test",
            engine_version="0.1.0",
            started_at=datetime.now(timezone.utc),
        ),
        pages=[
            page(1, VI_SENTENCE),
            page(2, EN_SENTENCE),
            page(3, ""),
        ],
    )


def test_detect_language_per_page_maps_each_page():
    doc = _doc_with_pages()
    results = detect_language_per_page(doc)

    assert len(results) == 3
    assert [r["page_number"] for r in results] == [1, 2, 3]
    assert results[0]["code"] == "vi"
    assert results[1]["code"] == "en"
    assert results[2]["code"] == "unknown"


def test_detect_language_per_page_does_not_mutate_document():
    doc = _doc_with_pages()
    before = doc.model_dump()
    detect_language_per_page(doc)
    assert doc.model_dump() == before
