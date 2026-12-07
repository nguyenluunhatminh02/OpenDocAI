"""TEST-DEPTH: pipeline-criticals edge cases not covered by first-pass tests.

Complements ``test_pipeline_critical_fixes.py`` (sha256, deskew, artifact keys,
evidence validation), ``test_pipeline_llm_depth.py`` (empty inputs, Vietnamese,
feature-flag off, error envelope), and ``test_pipeline_wiring.py`` (language
detection, quality rules, hybrid merge, deskew bbox) with:

- Helper function edge cases: ``_norm_bbox``, ``_detect_mime``,
  ``_image_to_pdf_bytes``, ``_layout_covers_native``
- Zero-byte file handling in pipeline
- Boundary page numbers (0, negative) in API context
- Export format validation (invalid format parameter)
- Mixed unicode normalization edge cases
- OCR coordinate normalization with zero dimensions
- Layout coverage threshold boundaries

No network: all tests are offline and use fixtures or in-memory data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendoc_ai.config import Settings
from opendoc_ai.pipeline import (
    _detect_mime,
    _image_to_pdf_bytes,
    _layout_covers_native,
    _norm_bbox,
    _png_dimensions,
    run_pipeline,
)
from opendoc_ai.schemas import BBox, Confidence, Element, ElementType, Provenance

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helper function edge cases
# ---------------------------------------------------------------------------


def test_norm_bbox_clamps_out_of_range_coordinates():
    """_norm_bbox clamps coordinates to [0, 1] range."""
    # Coordinates outside [0, 1] after normalization
    bbox = _norm_bbox(150, 150, 200, 200, 100, 100)
    assert bbox.x0 == 1.0  # 150/100 = 1.5, clamped to 1.0
    assert bbox.y0 == 1.0
    assert bbox.x1 == 1.0  # 200/100 = 2.0, clamped to 1.0
    assert bbox.y1 == 1.0


def test_norm_bbox_handles_zero_dimensions():
    """_norm_bbox returns zero bbox when width/height is zero."""
    bbox = _norm_bbox(10, 10, 20, 20, 0, 0)
    assert bbox.x0 == 0.0
    assert bbox.y0 == 0.0
    assert bbox.x1 == 0.0
    assert bbox.y1 == 0.0


def test_norm_bbox_negative_coordinates_clamped():
    """_norm_bbox clamps negative coordinates to 0."""
    bbox = _norm_bbox(-10, -10, 50, 50, 100, 100)
    assert bbox.x0 == 0.0  # -10/100 = -0.1, clamped to 0.0
    assert bbox.y0 == 0.0
    assert bbox.x1 == 0.5
    assert bbox.y1 == 0.5


def test_detect_mime_pdf():
    """_detect_mime identifies PDF by magic bytes."""
    assert _detect_mime(b"%PDF-1.4") == "application/pdf"
    assert _detect_mime(b"%PDF-1.7 some content") == "application/pdf"


def test_detect_mime_png():
    """_detect_mime identifies PNG by magic bytes."""
    png_magic = b"\x89PNG\r\n\x1a\n"
    assert _detect_mime(png_magic) == "image/png"
    assert _detect_mime(png_magic + b"more data") == "image/png"


def test_detect_mime_jpeg():
    """_detect_mime identifies JPEG by magic bytes."""
    jpeg_magic = b"\xff\xd8\xff"
    assert _detect_mime(jpeg_magic) == "image/jpeg"
    assert _detect_mime(jpeg_magic + b"\xe0\x00\x10") == "image/jpeg"


def test_detect_mime_unknown():
    """_detect_mime returns octet-stream for unknown formats."""
    assert _detect_mime(b"not a known format") == "application/octet-stream"
    assert _detect_mime(b"") == "application/octet-stream"
    assert _detect_mime(b"\x00\x00\x00\x00") == "application/octet-stream"


def test_image_to_pdf_bytes_png(tmp_path):
    """_image_to_pdf_bytes wraps PNG into a single-page PDF."""
    try:
        from PIL import Image

        img = Image.new("RGB", (100, 100), (255, 0, 0))
        png_path = tmp_path / "test.png"
        img.save(png_path, "PNG")
        png_bytes = png_path.read_bytes()

        pdf_bytes = _image_to_pdf_bytes(png_bytes, "image/png")

        # Result is a valid PDF
        assert pdf_bytes.startswith(b"%PDF-")
        # Can be opened by pymupdf
        import pymupdf
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        assert doc.page_count == 1
        doc.close()
    except ImportError:
        pytest.skip("PIL not available")


def test_image_to_pdf_bytes_jpeg(tmp_path):
    """_image_to_pdf_bytes wraps JPEG into a single-page PDF."""
    try:
        from PIL import Image

        img = Image.new("RGB", (100, 100), (0, 255, 0))
        jpeg_path = tmp_path / "test.jpg"
        img.save(jpeg_path, "JPEG")
        jpeg_bytes = jpeg_path.read_bytes()

        pdf_bytes = _image_to_pdf_bytes(jpeg_bytes, "image/jpeg")

        assert pdf_bytes.startswith(b"%PDF-")
        import pymupdf
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        assert doc.page_count == 1
        doc.close()
    except ImportError:
        pytest.skip("PIL not available")


def test_layout_covers_native_empty_inputs():
    """_layout_covers_native returns False for empty inputs."""
    assert _layout_covers_native([], []) is False
    assert _layout_covers_native([], [Element(
        id="l0", type=ElementType.paragraph, text="layout",
        reading_order=0, bbox=BBox(x0=0.1, y0=0.1, x1=0.5, y1=0.2),
        confidence=Confidence(value=0.9),
        provenance=Provenance(engine="test", page_number=1),
    )]) is False
    assert _layout_covers_native([Element(
        id="n0", type=ElementType.paragraph, text="native",
        reading_order=0, bbox=BBox(x0=0.1, y0=0.1, x1=0.5, y1=0.2),
        confidence=Confidence(value=0.9),
        provenance=Provenance(engine="test", page_number=1),
    )], []) is False


def _bbox_like(x0, y0, x1, y1):
    """Duck-typed bbox carrier: the helper reads .x0/.y0/.x1/.y1 directly."""
    from types import SimpleNamespace

    return SimpleNamespace(x0=x0, y0=y0, x1=x1, y1=y1)


def test_layout_covers_native_below_threshold():
    """_layout_covers_native returns False when coverage is below threshold."""
    native = [_bbox_like(0.1, 0.1, 0.5, 0.2)]
    # Layout box covers only ~30% of native element (below 60% threshold)
    layout = [_bbox_like(0.1, 0.1, 0.22, 0.2)]

    assert _layout_covers_native(native, layout) is False


def test_layout_covers_native_above_threshold():
    """_layout_covers_native returns True when coverage exceeds threshold."""
    native = [_bbox_like(0.1, 0.1, 0.5, 0.2)]
    # Layout box fully covers the native element (above 60% threshold)
    layout = [_bbox_like(0.1, 0.1, 0.5, 0.2)]

    assert _layout_covers_native(native, layout) is True


# ---------------------------------------------------------------------------
# Zero-byte file handling
# ---------------------------------------------------------------------------


def test_pipeline_rejects_zero_byte_file(tmp_path):
    """Pipeline raises ValueError for zero-byte files."""
    empty_file = tmp_path / "empty.pdf"
    empty_file.write_bytes(b"")

    settings = Settings(enable_ocr=False, data_dir=tmp_path)

    with pytest.raises(Exception):  # Could be ValueError or pymupdf error
        run_pipeline(
            empty_file,
            document_id="doc_empty",
            processing_run_id="run_empty",
            settings=settings,
        )


# ---------------------------------------------------------------------------
# Boundary page numbers in API context
# ---------------------------------------------------------------------------


def _seed_succeeded_run_with_page(app_client, make_run, store, *, run_id: str, doc_id: str):
    """Seed a succeeded run + canonical_document artifact with one page."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.repository import add_artifact

    make_run(run_id=run_id, doc_id=doc_id, status="succeeded")
    canonical = {
        "schema_version": "1.0",
        "document": {"id": doc_id, "page_count": 1},
        "pages": [{"page_number": 1, "width": 595, "height": 842, "elements": []}],
    }
    raw = json.dumps(canonical).encode("utf-8")
    key = f"runs/{run_id}/canonical_document"
    store.put(key, raw, content_type="application/json")
    with get_session() as session:
        add_artifact(
            session,
            run_id=run_id,
            artifact_type="canonical_document",
            object_key=key,
            mime_type="application/json",
            size_bytes=len(raw),
        )


def test_api_page_number_zero_returns_404(app_client, make_run, store):
    """GET /runs/{id}/pages/0 returns 404 (page numbers are 1-indexed)."""
    run_id = "run_page_zero"
    _seed_succeeded_run_with_page(app_client, make_run, store, run_id=run_id, doc_id="doc_page_zero")

    resp = app_client.get(f"/api/v1/runs/{run_id}/pages/0")

    assert resp.status_code == 404
    body = resp.json()
    assert body["message"] == "page_not_found"


def test_api_page_number_negative_returns_404(app_client, make_run, store):
    """GET /runs/{id}/pages/-1 returns 404 (page numbers are 1-indexed)."""
    run_id = "run_page_neg"
    _seed_succeeded_run_with_page(app_client, make_run, store, run_id=run_id, doc_id="doc_page_neg")

    resp = app_client.get(f"/api/v1/runs/{run_id}/pages/-1")

    assert resp.status_code == 404
    body = resp.json()
    assert body["message"] == "page_not_found"


def test_api_page_number_beyond_range_returns_404(app_client, make_run, store):
    """GET /runs/{id}/pages/999 returns 404 when page does not exist."""
    run_id = "run_page_range"
    _seed_succeeded_run_with_page(app_client, make_run, store, run_id=run_id, doc_id="doc_page_range")

    resp = app_client.get(f"/api/v1/runs/{run_id}/pages/999")

    assert resp.status_code == 404
    body = resp.json()
    assert body["message"] == "page_not_found"


# ---------------------------------------------------------------------------
# Export format validation
# ---------------------------------------------------------------------------


def test_api_export_invalid_format_returns_422(app_client, make_run):
    """GET /runs/{id}/export?format=invalid returns 422 validation error."""
    run_id = make_run(run_id="run_export_invalid", doc_id="doc_export_invalid", status="succeeded")

    resp = app_client.get(f"/api/v1/runs/{run_id}/export?format=invalid")

    # Invalid format parameter should be rejected
    assert resp.status_code == 422


def test_api_export_format_pdf_not_supported(app_client, make_run):
    """GET /runs/{id}/export?format=pdf returns 422 (only md/json/txt supported)."""
    run_id = make_run(run_id="run_export_pdf", doc_id="doc_export_pdf", status="succeeded")

    resp = app_client.get(f"/api/v1/runs/{run_id}/export?format=pdf")

    # PDF export is not supported
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Mixed unicode normalization edge cases
# ---------------------------------------------------------------------------


def test_mixed_nfc_nfd_in_document_text():
    """Document with mixed NFC/NFD text is handled correctly."""
    import unicodedata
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

    # Mix NFC and NFD forms in the same document
    nfc_text = unicodedata.normalize("NFC", "Hóa đơn")
    nfd_text = unicodedata.normalize("NFD", "Tổng cộng")

    doc = MockDocument([
        MockPage([
            MockElement(nfc_text),
            MockElement(nfd_text),
        ])
    ])

    text = _extract_document_text(doc)

    # Both forms should be present in extracted text
    assert nfc_text in text
    assert nfd_text in text


def test_unicode_whitespace_only_elements_skipped():
    """Elements with only unicode whitespace are skipped in text extraction."""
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

    # Various unicode whitespace characters
    doc = MockDocument([
        MockPage([
            MockElement("   "),  # Regular spaces
            MockElement("\t\n"),  # Tab and newline
            MockElement(" "),  # Non-breaking space
            MockElement(" "),  # En quad
            MockElement("Valid text"),
        ])
    ])

    text = _extract_document_text(doc)

    # Only non-whitespace text should be present
    assert text == "Valid text"


# ---------------------------------------------------------------------------
# OCR coordinate normalization with zero dimensions
# ---------------------------------------------------------------------------


def test_ocr_elements_with_zero_dimensions():
    """_ocr_elements handles zero width/height gracefully."""
    from opendoc_ai.engines.ocr.base import OcrLine
    from opendoc_ai.pipeline import _ocr_elements

    lines = [
        OcrLine(text="Test line", x0=10, y0=10, x1=100, y1=30, confidence=0.9),
    ]

    # Zero dimensions should not crash
    elements = _ocr_elements(lines, page_number=1, engine_name="test", width_px=0, height_px=0)

    # Elements should still be created with clamped bbox
    assert len(elements) == 1
    assert elements[0].bbox.x0 == 0.0
    assert elements[0].bbox.y0 == 0.0


# ---------------------------------------------------------------------------
# PNG dimensions edge cases
# ---------------------------------------------------------------------------


def test_png_dimensions_valid_png():
    """_png_dimensions correctly extracts dimensions from valid PNG."""
    try:
        from PIL import Image
        import io

        # Create a 300x200 PNG
        img = Image.new("RGB", (300, 200), (0, 0, 255))
        buffer = io.BytesIO()
        img.save(buffer, "PNG")
        png_bytes = buffer.getvalue()

        dims = _png_dimensions(png_bytes)
        assert dims == (300, 200)
    except ImportError:
        pytest.skip("PIL not available")


def test_png_dimensions_truncated_ihdr():
    """_png_dimensions returns None for PNG with truncated IHDR."""
    # Valid PNG signature but truncated IHDR chunk
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\r" + b"IHDR" + b"\x00\x00"
    assert _png_dimensions(png_bytes) is None


def test_png_dimensions_corrupted_length():
    """_png_dimensions returns None for PNG with corrupted chunk length."""
    # Valid signature but invalid chunk length
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\xff\xff\xff\xff" + b"IHDR"
    assert _png_dimensions(png_bytes) is None


# ---------------------------------------------------------------------------
# Pipeline with image input (PNG/JPEG)
# ---------------------------------------------------------------------------


def test_pipeline_png_input_produces_pdf_artifacts(tmp_path):
    """PNG input is converted to PDF and produces normal artifacts."""
    try:
        from PIL import Image

        img = Image.new("RGB", (200, 200), (255, 255, 0))
        png_path = tmp_path / "test.png"
        img.save(png_path, "PNG")

        settings = Settings(enable_ocr=False, data_dir=tmp_path)
        result = run_pipeline(
            png_path,
            document_id="doc_png",
            processing_run_id="run_png",
            settings=settings,
        )

        # Pipeline should complete successfully
        assert result.document.document.mime_type == "image/png"
        assert result.document.document.page_count == 1
        assert "canonical_document" in result.artifacts
        assert "manifest" in result.artifacts
    except ImportError:
        pytest.skip("PIL not available")


def test_pipeline_jpeg_input_produces_pdf_artifacts(tmp_path):
    """JPEG input is converted to PDF and produces normal artifacts."""
    try:
        from PIL import Image

        img = Image.new("RGB", (200, 200), (0, 255, 255))
        jpeg_path = tmp_path / "test.jpg"
        img.save(jpeg_path, "JPEG")

        settings = Settings(enable_ocr=False, data_dir=tmp_path)
        result = run_pipeline(
            jpeg_path,
            document_id="doc_jpeg",
            processing_run_id="run_jpeg",
            settings=settings,
        )

        assert result.document.document.mime_type == "image/jpeg"
        assert result.document.document.page_count == 1
        assert "canonical_document" in result.artifacts
    except ImportError:
        pytest.skip("PIL not available")


# ---------------------------------------------------------------------------
# Feature-flag off edge cases
# ---------------------------------------------------------------------------


def test_pipeline_with_all_optional_features_off(tmp_path, monkeypatch):
    """Pipeline with OCR, KIE, LLM, and page images all off produces baseline artifacts."""
    monkeypatch.delenv("OPENDOC_EXTRACT_SCHEMA", raising=False)
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    settings = Settings(
        enable_ocr=False,
        data_dir=tmp_path,
        render_page_images=False,
        llm_provider=None,
    )

    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_all_off",
        processing_run_id="run_all_off",
        settings=settings,
    )

    # Baseline artifacts present
    assert "canonical_document" in result.artifacts
    assert "manifest" in result.artifacts
    assert "markdown" in result.artifacts

    # Optional artifacts absent
    assert "extraction" not in result.artifacts
    assert "extraction_llm" not in result.artifacts
    assert not any(k.startswith("page_image") for k in result.artifacts)


# ---------------------------------------------------------------------------
# Error envelope shape in pipeline context
# ---------------------------------------------------------------------------


def test_pipeline_error_does_not_leak_sensitive_data(tmp_path, monkeypatch):
    """Pipeline errors do not leak API keys or document content."""
    from opendoc_ai.extraction import llm_gate

    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    settings = Settings(
        enable_ocr=False,
        data_dir=tmp_path,
        llm_provider="openai-compatible",
        llm_api_key="secret-key-12345",
        llm_base_url="http://127.0.0.1:9/v1",
    )

    # Mock LLM to raise with sensitive data in error message
    def fake_chat(self, messages, **kwargs):
        raise llm_gate.LlmError("Failed with key secret-key-12345 and doc content")

    monkeypatch.setattr(llm_gate.LlmClient, "chat_completion", fake_chat)

    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_error",
        processing_run_id="run_error",
        settings=settings,
    )

    # Pipeline should complete despite LLM error
    assert "canonical_document" in result.artifacts

    # If extraction_llm artifact exists, check it doesn't leak sensitive data
    if "extraction_llm" in result.artifacts:
        payload = result.artifacts["extraction_llm"].decode("utf-8")
        # The error envelope should not contain the API key or document content
        assert "secret-key-12345" not in payload
        # Error code should be generic
        assert "LLM_UNAVAILABLE" in payload
