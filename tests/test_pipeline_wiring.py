"""Tests for the pipeline wiring work (Master Plan §10.2 stages D/E/G).

Covers:
- language detection attached to element attributes / document languages,
  without rewriting the original text,
- optional extra quality rules (duplicate text / reading order) merged into the
  quality report,
- optional KIE extraction artifact (default OFF),
- optional rendered page image persistence (default OFF),
- the hybrid merge helper and deskew-bbox inverse helper behave sanely.

Everything is guarded so absent optional dependencies (cv2 / OCR) never fail
the suite — those branches simply skip.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from opendoc_ai.config import Settings
from opendoc_ai.pipeline import (
    PipelineResult,
    _inverse_deskew_bbox,
    _merge_hybrid_elements,
    run_pipeline,
)
from opendoc_ai.schemas import BBox, Confidence, Element, ElementType, Provenance

FIXTURE = Path(__file__).parent / "fixtures" / "simple.pdf"


def _run(tmp_path: Path, **settings_kwargs) -> PipelineResult:
    settings = Settings(enable_ocr=False, data_dir=tmp_path, **settings_kwargs)
    assert FIXTURE.is_file(), f"missing fixture: {FIXTURE}"
    return run_pipeline(
        FIXTURE,
        document_id="doc_test",
        processing_run_id="run_test",
        settings=settings,
    )


def test_language_attached_without_rewriting_text(tmp_path):
    result = _run(tmp_path)
    page = result.document.pages[0]
    assert page.elements, "fixture should yield native elements"
    # Original text is preserved verbatim.
    original_texts = [el.text for el in page.elements]
    assert any("Hello OpenDoc" in t for t in original_texts)
    # Every element carries a language hint (fixture is English).
    assert all("language" in el.attributes for el in page.elements)
    assert "en" in result.document.document.languages


def test_page_metadata_defaults_are_off(tmp_path):
    result = _run(tmp_path)
    for page in result.document.pages:
        assert page.rendered_image_key is None
        assert page.render_dpi is None
        assert page.deskew_angle_deg == 0.0
    # No page image artifacts by default.
    assert not any(k.startswith("page_image") for k in result.artifacts)


def test_render_page_images_when_enabled(tmp_path):
    result = _run(tmp_path, render_page_images=True)
    page = result.document.pages[0]
    assert page.rendered_image_key is not None
    assert page.render_dpi == 200
    assert "page_image_p0001" in result.artifacts
    # The persisted bytes are a real PNG.
    assert result.artifacts["page_image_p0001"].startswith(b"\x89PNG\r\n\x1a\n")


def test_kie_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENDOC_EXTRACT_SCHEMA", raising=False)
    result = _run(tmp_path)
    assert "extraction" not in result.artifacts


def test_kie_artifact_when_opted_in(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_EXTRACT_SCHEMA", "invoice")
    result = _run(tmp_path)
    assert "extraction" in result.artifacts
    import json

    payload = json.loads(result.artifacts["extraction"])
    assert isinstance(payload, dict)
    assert payload, "KIE should return a field map even when all are not_found"


def test_extra_quality_rules_merged(tmp_path):
    """Duplicate paragraphs across pages should surface a quality warning."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    body = "This is a duplicated paragraph that appears twice in the document body."
    page.insert_text((72, 100), body, fontsize=11)
    page.insert_text((72, 160), body, fontsize=11)
    pdf_path = tmp_path / "dupe.pdf"
    doc.save(str(pdf_path))
    doc.close()

    settings = Settings(enable_ocr=False, data_dir=tmp_path)
    result = run_pipeline(
        pdf_path,
        document_id="doc_dupe",
        processing_run_id="run_dupe",
        settings=settings,
    )
    codes = {w.code for w in result.quality.warnings}
    assert "DUPLICATE_TEXT_SUSPECTED" in codes


def test_merge_hybrid_prefers_native_and_dedups():
    def el(eid, text, x0, y0, x1, y1, order=0):
        return Element(
            id=eid,
            type=ElementType.paragraph,
            text=text,
            reading_order=order,
            bbox=BBox(x0=x0, y0=y0, x1=x1, y1=y1),
            confidence=Confidence(value=0.9),
            provenance=Provenance(engine="test", page_number=1),
        )

    native = [el("n0", "Native line", 0.1, 0.1, 0.5, 0.2)]
    # ocr_overlap exactly overlaps native and should be dropped (IoU high).
    ocr_overlap = el("o0", "Native line", 0.1, 0.1, 0.5, 0.2)
    # ocr_new sits in an uncovered region and should be kept.
    ocr_new = el("o1", "Scanned insert", 0.6, 0.6, 0.9, 0.7)

    merged = _merge_hybrid_elements(native, [ocr_overlap, ocr_new])
    texts = [e.text for e in merged]
    assert "Native line" in texts
    assert "Scanned insert" in texts
    assert texts.count("Native line") == 1
    # Reading order is contiguous after merge.
    assert [e.reading_order for e in merged] == list(range(len(merged)))


def test_inverse_deskew_noop_at_zero():
    bbox = BBox(x0=0.1, y0=0.2, x1=0.3, y1=0.4)
    assert _inverse_deskew_bbox(bbox, 0.0, 100, 100) == bbox


def test_inverse_deskew_center_point_is_stable():
    # A box centered on the page should map near itself.
    bbox = BBox(x0=0.45, y0=0.45, x1=0.55, y1=0.55)
    out = _inverse_deskew_bbox(bbox, 5.0, 200, 200)
    assert -0.05 <= out.x0 - bbox.x0 <= 0.05
    assert -0.05 <= out.y0 - bbox.y0 <= 0.05
    assert 0.0 <= out.x0 <= out.x1 <= 1.0
