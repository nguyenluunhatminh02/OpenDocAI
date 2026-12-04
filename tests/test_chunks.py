"""Tests for hierarchy-aware RAG chunking."""

from __future__ import annotations

from datetime import datetime, timezone

from opendoc_ai.export.chunks import Chunk, chunk_document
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


def _bbox() -> BBox:
    return BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.1)


def _element(
    element_id: str,
    element_type: ElementType,
    text: str,
    order: int,
    page: int = 1,
) -> Element:
    return Element(
        id=element_id,
        type=element_type,
        text=text,
        reading_order=order,
        bbox=_bbox(),
        provenance=Provenance(engine="native-pdf", page_number=page),
    )


def _doc(pages: list[Page]) -> CanonicalDocument:
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id="doc_1",
            source_name="sample.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=len(pages),
        ),
        processing=Processing(
            processing_run_id="run_1",
            engine="pipeline",
            engine_version="0.1.0",
            started_at=now,
            completed_at=now,
        ),
        pages=pages,
    )


def _multi_page_doc() -> CanonicalDocument:
    page_one = Page(
        page_number=1,
        width=612,
        height=792,
        elements=[
            _element("p1_title", ElementType.title, "Báo cáo tài chính", 0),
            _element("p1_h", ElementType.section_heading, "Phần 1: Tổng quan", 1),
            _element("p1_p1", ElementType.paragraph, "Nội dung tiếng Việt trang một.", 2),
            _element("p1_p2", ElementType.paragraph, "Đoạn thứ hai của trang một.", 3),
        ],
    )
    page_two = Page(
        page_number=2,
        width=612,
        height=792,
        elements=[
            _element("p2_h", ElementType.section_heading, "Phần 2: Chi tiết", 0, page=2),
            _element("p2_p1", ElementType.paragraph, "Trang thứ hai có nội dung riêng.", 1, page=2),
        ],
    )
    return _doc([page_one, page_two])


def test_chunks_cover_pages_with_metadata():
    chunks = chunk_document(_multi_page_doc())
    assert chunks, "expected at least one chunk"
    for chunk in chunks:
        assert isinstance(chunk, dict)
        assert chunk["chunk_id"].startswith("chunk_")
        assert isinstance(chunk["page_number"], int)
        assert chunk["page_number"] in (1, 2)
        assert chunk["element_ids"], "every chunk must reference elements"
        assert chunk["source"] == "sample.pdf"
        assert chunk["text"].strip()


def test_chunks_never_span_pages():
    chunks = chunk_document(_multi_page_doc(), max_chars=40, overlap=0)
    # Elements on page 1 vs page 2 use distinct id prefixes.
    for chunk in chunks:
        prefixes = {eid.split("_")[0] for eid in chunk["element_ids"]}
        assert len(prefixes) == 1, f"chunk mixed pages: {chunk['element_ids']}"
    assert {c["page_number"] for c in chunks} == {1, 2}


def test_heading_path_is_populated():
    chunks = chunk_document(_multi_page_doc())
    paths = [c["heading_path"] for c in chunks]
    assert any(path for path in paths), "heading_path must be present somewhere"
    # The title + section heading are active once we reach body paragraphs.
    paragraph_chunks = [c for c in chunks if "p1_p1" in c["element_ids"]]
    assert paragraph_chunks, "paragraph chunk missing"
    assert paragraph_chunks[0]["heading_path"] == [
        "Báo cáo tài chính",
        "Phần 1: Tổng quan",
    ]
    # Page 2 has its own section heading; the page-1 section must not leak.
    page_two_chunks = [c for c in chunks if c["page_number"] == 2 and c["text"]]
    assert page_two_chunks
    assert page_two_chunks[0]["heading_path"] == ["Phần 2: Chi tiết"]


def test_total_text_coverage_is_non_empty():
    doc = _multi_page_doc()
    chunks = chunk_document(doc)
    covered = " ".join(c["text"] for c in chunks)
    for page in doc.pages:
        for element in page.elements:
            if element.text.strip():
                assert element.text.strip() in covered, f"missing {element.id}"


def test_long_element_is_split_and_respects_max_chars():
    long_text = "x" * 250
    doc = _doc(
        [
            Page(
                page_number=1,
                width=612,
                height=792,
                elements=[_element("long", ElementType.paragraph, long_text, 0)],
            )
        ]
    )
    chunks = chunk_document(doc, max_chars=100, overlap=10)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk["text"]) <= 100
        assert chunk["element_ids"] == ["long"]
    # All characters are represented across the split chunks.
    assert sum(len(c["text"]) for c in chunks) >= len(long_text)


def test_chunk_dataclass_roundtrip():
    chunk = Chunk(
        chunk_id="chunk_0000",
        text="hello",
        page_number=1,
        element_ids=["a"],
        heading_path=["H"],
        source="s.pdf",
    )
    data = chunk.to_dict()
    assert data == {
        "chunk_id": "chunk_0000",
        "text": "hello",
        "page_number": 1,
        "element_ids": ["a"],
        "heading_path": ["H"],
        "source": "s.pdf",
    }


def test_invalid_parameters_rejected():
    import pytest

    doc = _multi_page_doc()
    with pytest.raises(ValueError):
        chunk_document(doc, max_chars=0)
    with pytest.raises(ValueError):
        chunk_document(doc, max_chars=100, overlap=100)
