"""Tests for HTML and plain-text export modules."""

from __future__ import annotations

from datetime import datetime, timezone

from opendoc_ai.export.html import canonical_to_html
from opendoc_ai.export.text import canonical_to_text
from opendoc_ai.schemas import (
    BBox,
    CanonicalDocument,
    DocumentMeta,
    Element,
    ElementType,
    Page,
    Processing,
    Provenance,
    TableCell,
)


def _bbox() -> BBox:
    return BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.1)


def _element(
    element_id: str,
    element_type: ElementType,
    text: str,
    order: int,
    **kwargs,
) -> Element:
    return Element(
        id=element_id,
        type=element_type,
        text=text,
        reading_order=order,
        bbox=_bbox(),
        provenance=Provenance(engine="native-pdf", page_number=1),
        **kwargs,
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


def _sample_doc() -> CanonicalDocument:
    page_one = Page(
        page_number=1,
        width=612,
        height=792,
        elements=[
            _element("e0", ElementType.title, "Báo cáo tài chính", 0),
            _element("e1", ElementType.section_heading, "Phần 1", 1),
            _element("e2", ElementType.paragraph, "Nội dung tiếng Việt.", 2),
            _element(
                "e3",
                ElementType.table,
                "",
                3,
                row_count=2,
                column_count=2,
                header_rows=[0],
                cells=[
                    TableCell(row=0, column=0, text="Ô A1"),
                    TableCell(row=0, column=1, text="<b>Ô B1</b>"),
                    TableCell(row=1, column=0, text="A2"),
                    TableCell(row=1, column=1, text="B2"),
                ],
            ),
        ],
    )
    page_two = Page(
        page_number=2,
        width=612,
        height=792,
        elements=[
            _element("e4", ElementType.paragraph, "Trang thứ hai.", 0),
        ],
    )
    return _doc([page_one, page_two])


def test_html_is_full_page_with_page_sections():
    html = canonical_to_html(_sample_doc())
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "<html" in html
    assert "</html>" in html
    assert html.count('class="page"') == 2
    assert 'data-page-number="1"' in html
    assert 'data-page-number="2"' in html
    assert "<table>" in html


def test_html_escapes_script_injection():
    doc = _doc(
        [
            Page(
                page_number=1,
                width=612,
                height=792,
                elements=[
                    _element(
                        "e0",
                        ElementType.paragraph,
                        "<script>alert('xss')</script>",
                        0,
                    )
                ],
            )
        ]
    )
    html = canonical_to_html(doc)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_html_renders_headings_and_table_cells():
    html = canonical_to_html(_sample_doc())
    assert "<h1" in html and "Báo cáo tài chính" in html
    assert "<h2" in html and "Phần 1" in html
    assert "<th" in html  # header row rendered as <th>
    assert "Ô A1" in html
    # Cell text itself is escaped too.
    assert "&lt;b&gt;Ô B1&lt;/b&gt;" in html


def test_text_contains_element_text_and_page_markers():
    text = canonical_to_text(_sample_doc())
    assert "Nội dung tiếng Việt." in text
    assert "Trang thứ hai." in text
    assert "Page 1" in text
    assert "Page 2" in text


def test_text_expands_table_rows_tab_separated():
    text = canonical_to_text(_sample_doc())
    assert "Ô A1\t<b>Ô B1</b>" in text
    assert "A2\tB2" in text
    assert "sample.pdf" in text
