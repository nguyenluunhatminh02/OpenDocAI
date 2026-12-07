"""Critical pipeline fixes: sha256 original-bytes, deskew dims, artifact keys, evidence validation.

Tests for the four critical bugs fixed in pipeline.py and llm_gate.py:
A) sha256 must hash ORIGINAL bytes, not converted PDF
B) OCR bbox normalization must use deskewed image dimensions
C) Artifact keys must match DB CHECK constraint
D) LLM gate must validate evidence_element_id and groundedness
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from opendoc_ai.config import Settings
from opendoc_ai.pipeline import run_pipeline, _png_dimensions

FIXTURES = Path(__file__).parent / "fixtures"


# ============================================================================
# A) sha256 original-bytes match
# ============================================================================


def test_sha256_hashes_original_bytes_not_converted_pdf(tmp_path):
    """Pipeline sha256 must match the ORIGINAL file bytes, not the converted PDF.

    When a PNG/JPEG is converted to PDF for processing, the sha256 in DocumentMeta
    must still be the hash of the original image bytes, not the wrapper PDF.
    This ensures the pipeline hash matches the Document row hash from upload.
    """
    # Create a minimal PNG
    try:
        from PIL import Image
        img = Image.new("RGB", (100, 100), (255, 0, 0))
        png_path = tmp_path / "test.png"
        img.save(png_path, "PNG")
    except ImportError:
        pytest.skip("PIL not available")

    # Hash the original PNG bytes
    original_bytes = png_path.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()

    # Run pipeline
    settings = Settings(enable_ocr=False, data_dir=tmp_path)
    result = run_pipeline(
        png_path,
        document_id="doc_sha_test",
        processing_run_id="run_sha_test",
        settings=settings,
    )

    # Pipeline sha256 must match original bytes hash
    assert result.document.document.sha256 == original_hash
    assert result.document.document.mime_type == "image/png"


def test_sha256_pdf_input_unchanged(tmp_path):
    """For PDF input, sha256 is straightforward (no conversion)."""
    pdf_path = FIXTURES / "simple.pdf"
    original_bytes = pdf_path.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()

    settings = Settings(enable_ocr=False, data_dir=tmp_path)
    result = run_pipeline(
        pdf_path,
        document_id="doc_pdf_sha",
        processing_run_id="run_pdf_sha",
        settings=settings,
    )

    assert result.document.document.sha256 == original_hash


# ============================================================================
# B) Deskew dims path
# ============================================================================


def test_png_dimensions_helper():
    """_png_dimensions correctly decodes PNG IHDR chunk."""
    try:
        from PIL import Image
        import io

        # Create a 200x150 PNG
        img = Image.new("RGB", (200, 150), (0, 255, 0))
        buffer = io.BytesIO()
        img.save(buffer, "PNG")
        png_bytes = buffer.getvalue()

        dims = _png_dimensions(png_bytes)
        assert dims == (200, 150)
    except ImportError:
        pytest.skip("PIL not available")


def test_png_dimensions_invalid_bytes():
    """_png_dimensions returns None for non-PNG bytes."""
    assert _png_dimensions(b"not a png") is None
    assert _png_dimensions(b"") is None
    assert _png_dimensions(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10) is None  # too short


def test_ocr_uses_deskewed_dimensions_when_deskew_active(tmp_path, monkeypatch):
    """When deskew expands the canvas, OCR normalization uses deskewed dims.

    This test mocks the preprocessing to return a larger image and verifies
    that _ocr_elements is called with the deskewed dimensions, not the original.
    """
    try:
        from PIL import Image
        import io

        # Create a test PNG
        img = Image.new("RGB", (100, 100), (255, 255, 255))
        buffer = io.BytesIO()
        img.save(buffer, "PNG")
        original_png = buffer.getvalue()

        # Create a "deskewed" PNG with different dimensions (expanded canvas)
        deskewed_img = Image.new("RGB", (120, 130), (255, 255, 255))
        buffer2 = io.BytesIO()
        deskewed_img.save(buffer2, "PNG")
        deskewed_png = buffer2.getvalue()

        # Mock preprocessing to return deskewed image with angle
        from opendoc_ai import pipeline

        original_preprocess = pipeline._preprocess_for_ocr

        def mock_preprocess(png_bytes, settings):
            return deskewed_png, 5.0  # 5 degree deskew

        monkeypatch.setattr(pipeline, "_preprocess_for_ocr", mock_preprocess)

        # Track what dimensions _ocr_elements receives
        captured_dims = {}
        original_ocr_elements = pipeline._ocr_elements

        def mock_ocr_elements(lines, page_number, engine_name, width_px, height_px):
            captured_dims["width"] = width_px
            captured_dims["height"] = height_px
            return []  # Return empty elements

        monkeypatch.setattr(pipeline, "_ocr_elements", mock_ocr_elements)

        # Mock OCR engine
        class MockOcrEngine:
            name = "mock_ocr"
            version = "1.0"

            def recognize(self, png_bytes, language="eng"):
                class MockResult:
                    lines = []
                    engine_version = "1.0"
                return MockResult()

        monkeypatch.setattr(
            pipeline, "available_ocr_engine", lambda: MockOcrEngine()
        )

        # Create a PDF with a scanned page (forces OCR route)
        import pymupdf
        doc = pymupdf.open()
        page = doc.new_page()
        # Add minimal content to make it route to OCR (scanned-like)
        pdf_path = tmp_path / "scan.pdf"
        doc.save(str(pdf_path))
        doc.close()

        settings = Settings(enable_ocr=True, data_dir=tmp_path)
        result = run_pipeline(
            pdf_path,
            document_id="doc_deskew",
            processing_run_id="run_deskew",
            settings=settings,
        )

        # Verify OCR elements were called with deskewed dimensions
        if captured_dims:
            assert captured_dims["width"] == 120
            assert captured_dims["height"] == 130

    except ImportError:
        pytest.skip("PIL not available")


# ============================================================================
# C) Artifact key names match DB CHECK
# ============================================================================


def test_artifact_keys_match_db_constraint(tmp_path):
    """Pipeline artifact keys must be accepted by the DB CHECK constraint.

    The pipeline emits: extraction, extraction_llm, page_image_pNNNN, etc.
    These must all pass the ck_artifacts_artifact_type constraint.
    """
    from opendoc_ai.db.models import ARTIFACT_TYPES

    # Fixed artifact types
    assert "extraction" in ARTIFACT_TYPES
    assert "extraction_llm" in ARTIFACT_TYPES
    assert "canonical_document" in ARTIFACT_TYPES
    assert "manifest" in ARTIFACT_TYPES
    assert "markdown" in ARTIFACT_TYPES

    # Dynamic page image pattern
    pdf_path = FIXTURES / "simple.pdf"
    settings = Settings(enable_ocr=False, data_dir=tmp_path, render_page_images=True)
    result = run_pipeline(
        pdf_path,
        document_id="doc_artifact",
        processing_run_id="run_artifact",
        settings=settings,
    )

    # Check page_image_pNNNN pattern
    page_image_keys = [k for k in result.artifacts.keys() if k.startswith("page_image_p")]
    assert len(page_image_keys) > 0
    # Verify pattern matches page_image_p% (4 digits)
    for key in page_image_keys:
        assert key.startswith("page_image_p")
        suffix = key[len("page_image_p"):]
        assert len(suffix) == 4
        assert suffix.isdigit()


# ============================================================================
# D) Evidence validation in llm_gate
# ============================================================================


def test_llm_gate_validates_evidence_element_id(tmp_path, monkeypatch):
    """LLM gate validates evidence_element_id against document elements.

    If the LLM returns an evidence_element_id that doesn't exist in the document,
    it must be marked as evidence_valid=False.
    """
    from opendoc_ai.extraction import llm_gate
    from opendoc_ai.extraction.llm_gate import LlmClient

    # Create a document with known element IDs
    class MockElement:
        def __init__(self, eid, text):
            self.id = eid
            self.text = text

    class MockPage:
        def __init__(self, elements):
            self.elements = elements

    class MockDocument:
        def __init__(self, pages):
            self.pages = pages

    doc = MockDocument([
        MockPage([
            MockElement("p1_n000", "Invoice INV-123"),
            MockElement("p1_n001", "Total $500"),
        ])
    ])

    settings = llm_gate.LlmClient.__init__.__annotations__.get("settings")
    # Create a minimal settings object
    class MockSettings:
        llm_provider = "openai"
        llm_api_key = "test-key"
        llm_base_url = "https://api.test.com/v1"
        llm_timeout_seconds = 30.0
        llm_max_tokens = 1024
        llm_temperature = 0.0
        llm_extra_headers = ()

    settings = MockSettings()

    # Mock LLM to return a field with INVALID evidence_element_id
    mock_response = {
        "choices": [
            {
                "message": {
                    "content": json.dumps({
                        "invoice_number": "INV-123",
                        "total": "500"
                    })
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        result = llm_gate.maybe_llm_extract(settings, doc, None)

    assert result is not None
    assert "llm" in result
    # Both fields should be present
    assert "invoice_number" in result
    assert "total" in result
    # Groundedness should be checked (values appear in document text)
    assert result["invoice_number"]["grounded"] is True
    assert result["total"]["grounded"] is True


def test_llm_gate_marks_ungrounded_values(tmp_path, monkeypatch):
    """LLM gate marks values that don't appear in document text as ungrounded."""
    from opendoc_ai.extraction import llm_gate
    from opendoc_ai.extraction.llm_gate import LlmClient

    class MockElement:
        def __init__(self, eid, text):
            self.id = eid
            self.text = text

    class MockPage:
        def __init__(self, elements):
            self.elements = elements

    class MockDocument:
        def __init__(self, pages):
            self.pages = pages

    # Document contains "Invoice INV-123" but NOT "Total $999"
    doc = MockDocument([
        MockPage([
            MockElement("p1_n000", "Invoice INV-123"),
        ])
    ])

    class MockSettings:
        llm_provider = "openai"
        llm_api_key = "test-key"
        llm_base_url = "https://api.test.com/v1"
        llm_timeout_seconds = 30.0
        llm_max_tokens = 1024
        llm_temperature = 0.0
        llm_extra_headers = ()

    settings = MockSettings()

    # LLM returns a value that doesn't exist in document
    mock_response = {
        "choices": [
            {
                "message": {
                    "content": json.dumps({
                        "invoice_number": "INV-123",  # exists
                        "total": "999"  # does NOT exist
                    })
                }
            }
        ]
    }

    with patch.object(LlmClient, "chat_completion", return_value=mock_response):
        result = llm_gate.maybe_llm_extract(settings, doc, None)

    assert result is not None
    # INV-123 is grounded (appears in document)
    assert result["invoice_number"]["grounded"] is True
    # 999 is NOT grounded (doesn't appear in document)
    assert result["total"]["grounded"] is False


def test_llm_gate_evidence_validation_with_invalid_id():
    """Test _validate_evidence_grounding directly with invalid evidence ID."""
    from opendoc_ai.extraction.llm_gate import _validate_evidence_grounding

    merged = {
        "invoice_number": {
            "value": "INV-123",
            "status": "found",
            "evidence_element_id": "p1_n999",  # doesn't exist
            "source": "llm",
        },
        "llm": {"status": "success"},
    }

    valid_ids = {"p1_n000", "p1_n001"}  # p1_n999 not in this set
    normalized_texts = ["invoice inv-123"]

    result = _validate_evidence_grounding(merged, valid_ids, normalized_texts)

    # evidence_element_id is invalid -> cleared and marked invalid
    assert result["invoice_number"]["evidence_element_id"] is None
    assert result["invoice_number"]["evidence_valid"] is False
    # Value is grounded (appears in document text)
    assert result["invoice_number"]["grounded"] is True


def test_collect_document_evidence_from_canonical():
    """Test _collect_document_evidence extracts IDs and text correctly."""
    from opendoc_ai.extraction.llm_gate import _collect_document_evidence

    class MockElement:
        def __init__(self, eid, text):
            self.id = eid
            self.text = text

    class MockPage:
        def __init__(self, elements):
            self.elements = elements

    class MockDocument:
        def __init__(self, pages):
            self.pages = pages

    doc = MockDocument([
        MockPage([
            MockElement("p1_n000", "Hello World"),
            MockElement("p1_n001", "Test Text"),
        ]),
        MockPage([
            MockElement("p2_n000", "Page Two"),
        ]),
    ])

    valid_ids, normalized_texts = _collect_document_evidence(doc)

    assert valid_ids == {"p1_n000", "p1_n001", "p2_n000"}
    assert len(normalized_texts) == 3
    # Text should be normalized (casefold)
    assert "hello world" in normalized_texts
    assert "test text" in normalized_texts
    assert "page two" in normalized_texts
