from pathlib import Path

import pytest

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.markdown import to_markdown

FIXTURES = Path(__file__).parent / "fixtures"


def _parse(name: str):
    engine = NativePdfEngine()
    return engine.process(
        FIXTURES / name,
        document_id="doc_test",
        processing_run_id="run_test",
    )


def test_simple_pdf_structure():
    doc = _parse("simple.pdf")
    assert doc.schema_version == "1.0"
    assert doc.document.page_count == 1
    assert len(doc.pages) == 1

    page = doc.pages[0]
    texts = [e.text for e in page.elements]
    assert any("Hello OpenDoc" in t for t in texts)

    # Every bbox is normalized and inside [0, 1].
    for el in page.elements:
        assert el.bbox.coordinate_space.value == "normalized_0_1"
        assert 0.0 <= el.bbox.x0 <= el.bbox.x1 <= 1.0
        assert 0.0 <= el.bbox.y0 <= el.bbox.y1 <= 1.0

    # Reading order is contiguous from 0.
    orders = [e.reading_order for e in page.elements]
    assert orders == list(range(len(orders)))


def test_rotation_is_inverted_into_rotated_frame():
    """A /Rotate 90 page must place the text where it appears after rotation.

    Fixture: 200x100 page, text inserted at top-left, then rotated 90.
    Rotated page rect is 100x200. PyMuPDF returns the *unrotated* bbox, so
    without inversion x0 would be ~0.05. With the rotation matrix applied the
    text lands near the right edge (x0 ~ 0.77), which is what we assert.
    """
    doc = _parse("rotated90.pdf")
    page = doc.pages[0]
    assert page.applied_rotation_deg == 90
    assert page.width == pytest.approx(100)
    assert page.height == pytest.approx(200)

    assert page.elements, "expected one text element"
    bbox = page.elements[0].bbox
    assert bbox.x0 > 0.7, f"rotation not applied, x0={bbox.x0}"
    assert bbox.y0 < 0.1, f"unexpected y0={bbox.y0}"


def test_blank_page_emits_warning():
    doc = _parse("blank.pdf")
    codes = [w.code for w in doc.warnings]
    assert "EMPTY_PAGE" in codes


def test_markdown_export_preserves_text():
    doc = _parse("simple.pdf")
    md = to_markdown(doc)
    assert "Hello OpenDoc" in md
    assert "<!-- page 1 -->" in md


def test_sha256_is_deterministic():
    a = _parse("simple.pdf")
    b = _parse("simple.pdf")
    assert a.document.sha256 == b.document.sha256
    assert len(a.document.sha256) == 64
