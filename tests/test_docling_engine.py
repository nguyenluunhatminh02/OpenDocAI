"""Tests for the Docling engine adapter.

Docling is an optional heavy dependency. The dimension helpers are pure
and tested unconditionally; end-to-end ``process()`` tests are skipped via
``importorskip`` when docling is not installed.
"""

from pathlib import Path

import pytest

from opendoc_ai.engines.docling_engine import DoclingEngine

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Dimension helpers (no docling required)
# ---------------------------------------------------------------------------


def test_read_page_dimensions_pdf():
    """PDF sources yield the rotated CropBox size in points (native_pdf contract)."""
    dims = DoclingEngine._read_page_dimensions(FIXTURES / "simple.pdf")

    assert 1 in dims
    width, height = dims[1]
    assert width == pytest.approx(300.0, abs=1.0)
    assert height == pytest.approx(400.0, abs=1.0)


def test_read_page_dimensions_multi_page():
    """Every page of a multi-page PDF gets its own dimensions."""
    dims = DoclingEngine._read_page_dimensions(FIXTURES / "multi_page.pdf")

    assert len(dims) == 3
    for page_num in (1, 2, 3):
        width, height = dims[page_num]
        assert width == pytest.approx(400.0, abs=1.0)
        assert height == pytest.approx(500.0, abs=1.0)


def test_read_page_dimensions_rotated_pdf():
    """A /Rotate 90 page reports the *rotated* rect, like native_pdf.py."""
    dims = DoclingEngine._read_page_dimensions(FIXTURES / "rotated90.pdf")

    width, height = dims[1]
    assert width == pytest.approx(100.0, abs=1.0)
    assert height == pytest.approx(200.0, abs=1.0)


def test_read_page_dimensions_image_is_pixels(tmp_path):
    """Image sources report pixel dimensions, not points.

    PyMuPDF will "open" a PNG given filetype="pdf" and report pixels*72/96,
    so the helper must branch on the magic bytes. Regression guard: a 64x48
    PNG must come back as (64, 48), never (48, 36).
    """
    from PIL import Image

    path = tmp_path / "page.png"
    Image.new("RGB", (64, 48), color="red").save(path)

    dims = DoclingEngine._read_page_dimensions(path)

    assert dims == {1: (64.0, 48.0)}


def test_read_page_dimensions_unknown_source_is_empty(tmp_path):
    """Non-PDF/non-image sources (e.g. docx) return {} for the caller to fill."""
    path = tmp_path / "doc.docx"
    path.write_bytes(b"PK\x03\x04fake-docx-bytes")

    assert DoclingEngine._read_page_dimensions(path) == {}


def test_docling_page_dimensions_reads_page_size():
    """Pages docling recorded are turned into {page_no: (w, h)}."""

    class _Size:
        width = 300.0
        height = 400.0

    class _Page:
        size = _Size()

    class _Doc:
        pages = {1: _Page(), 2: _Page()}

    assert DoclingEngine._docling_page_dimensions(_Doc()) == {
        1: (300.0, 400.0),
        2: (300.0, 400.0),
    }


def test_docling_page_dimensions_tolerates_missing_or_zero():
    """Missing pages attr, empty pages, and zero sizes all degrade safely."""

    class _ZeroSize:
        width = 0.0
        height = 0.0

    class _ZeroPage:
        size = _ZeroSize()

    class _EmptyDoc:
        pages = {}

    class _ZeroDoc:
        pages = {1: _ZeroPage()}

    assert DoclingEngine._docling_page_dimensions(_EmptyDoc()) == {}
    assert DoclingEngine._docling_page_dimensions(_ZeroDoc()) == {}
    assert DoclingEngine._docling_page_dimensions(object()) == {}


def test_available_false_without_docling():
    """available() must not raise when docling is absent."""
    from opendoc_ai.engines.docling_engine import available

    # In this environment docling is not installed; if it ever is, just
    # assert the boolean contract holds either way.
    assert isinstance(available(), bool)


# ---------------------------------------------------------------------------
# End-to-end process() (requires docling)
# ---------------------------------------------------------------------------


def _require_docling():
    pytest.importorskip("docling", reason="docling not installed")
    return DoclingEngine()


def test_process_page_dimensions_not_zero():
    """Page width/height must be real values, never 0.0."""
    engine = _require_docling()
    doc = engine.process(
        FIXTURES / "simple.pdf",
        document_id="doc_test",
        processing_run_id="run_test",
    )

    assert len(doc.pages) == 1
    page = doc.pages[0]

    assert page.width > 0.0, f"page.width is {page.width}, expected > 0"
    assert page.height > 0.0, f"page.height is {page.height}, expected > 0"
    # simple.pdf is 300x400 points
    assert page.width == pytest.approx(300.0, abs=1.0)
    assert page.height == pytest.approx(400.0, abs=1.0)


def test_process_multi_page_dimensions():
    """Every page of a multi-page PDF carries correct dimensions."""
    engine = _require_docling()
    doc = engine.process(
        FIXTURES / "multi_page.pdf",
        document_id="doc_test",
        processing_run_id="run_test",
    )

    assert len(doc.pages) == 3
    for page in doc.pages:
        assert page.width == pytest.approx(400.0, abs=1.0)
        assert page.height == pytest.approx(500.0, abs=1.0)


def test_process_bbox_within_page():
    """Element bboxes must live inside the page frame they reference."""
    engine = _require_docling()
    doc = engine.process(
        FIXTURES / "simple.pdf",
        document_id="doc_test",
        processing_run_id="run_test",
    )

    page = doc.pages[0]
    assert page.elements, "expected at least one element"

    for elem in page.elements:
        if elem.bbox is None:
            continue
        assert 0.0 <= elem.bbox.x0 <= elem.bbox.x1
        assert 0.0 <= elem.bbox.y0 <= elem.bbox.y1
        # page_points_top_left bboxes must fit the page frame
        if elem.bbox.coordinate_space.value == "page_points_top_left":
            assert elem.bbox.x1 <= page.width + 1.0
            assert elem.bbox.y1 <= page.height + 1.0
