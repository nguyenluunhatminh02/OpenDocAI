"""Document processing pipeline (Master Plan §10).

Orchestrates: load bytes -> per-page route -> native parse / OCR -> quality ->
artifacts. The pipeline is engine-agnostic; adapters live under ``engines``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pymupdf

from opendoc_ai.config import Settings
from opendoc_ai.engines.ocr.base import OcrLine
from opendoc_ai.engines.ocr.registry import available_ocr_engine
from opendoc_ai.engines.render import render_page
from opendoc_ai.quality import QualityReport, run_quality_checks
from opendoc_ai.routing import decide_route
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


@dataclass
class PipelineResult:
    document: CanonicalDocument
    quality: QualityReport
    artifacts: dict[str, bytes] = field(default_factory=dict)


def _norm_bbox(x0: float, y0: float, x1: float, y1: float, w: float, h: float) -> BBox:
    def clamp(v: float) -> float:
        return min(1.0, max(0.0, v))

    return BBox(
        x0=clamp(x0 / w) if w else 0.0,
        y0=clamp(y0 / h) if h else 0.0,
        x1=clamp(x1 / w) if w else 0.0,
        y1=clamp(y1 / h) if h else 0.0,
    )


def _native_elements(page: pymupdf.Page, page_number: int) -> list[Element]:
    elements: list[Element] = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if not text:
                continue
            rotated = pymupdf.Rect(line["bbox"]) * page.rotation_matrix
            elements.append(
                Element(
                    id=f"p{page_number}_n{len(elements):03d}",
                    type=ElementType.paragraph,
                    text=text,
                    reading_order=len(elements),
                    bbox=_norm_bbox(
                        rotated.x0, rotated.y0, rotated.x1, rotated.y1,
                        page.rect.width, page.rect.height,
                    ),
                    confidence=Confidence(value=None),
                    provenance=Provenance(engine="native-pdf", page_number=page_number),
                )
            )
    return elements


def _ocr_elements(
    lines: list[OcrLine], page_number: int, engine_name: str, width_px: int, height_px: int
) -> list[Element]:
    elements: list[Element] = []
    for line in lines:
        if not line.text.strip():
            continue
        elements.append(
            Element(
                id=f"p{page_number}_o{len(elements):03d}",
                type=ElementType.paragraph,
                text=line.text,
                reading_order=len(elements),
                bbox=_norm_bbox(line.x0, line.y0, line.x1, line.y1, width_px, height_px),
                confidence=Confidence(value=line.confidence, kind="engine_score"),
                provenance=Provenance(engine=engine_name, page_number=page_number),
            )
        )
    return elements


def _cv2_available() -> bool:
    """True when the optional OpenCV preprocessing backend can be imported."""
    try:
        import cv2  # noqa: F401
    except Exception:
        return False
    return True


def _preprocess_for_ocr(png_bytes: bytes, settings: Settings) -> tuple[bytes, float]:
    """Optionally deskew + denoise a rendered page before OCR (Stage D).

    Returns ``(png_bytes, deskew_angle_deg)``. Both steps are guarded: if
    OpenCV is absent, or any step errors, the original bytes are returned with
    ``deskew_angle_deg == 0.0``. Preprocessing never breaks a run.
    """
    if not _cv2_available():
        return png_bytes, 0.0
    try:
        from opendoc_ai.preprocessing.image import denoise, deskew

        deskewed, angle = deskew(png_bytes)
        cleaned = denoise(deskewed)
        return cleaned, float(angle)
    except Exception:
        return png_bytes, 0.0


def _png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    """Decode width/height from PNG IHDR chunk without requiring PIL.

    PNG structure: 8-byte signature, then IHDR chunk with 4-byte length,
    4-byte 'IHDR' marker, 4-byte width, 4-byte height. Returns (width, height)
    or None if the bytes are not a valid PNG.
    """
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    import struct
    try:
        width = struct.unpack(">I", png_bytes[16:20])[0]
        height = struct.unpack(">I", png_bytes[20:24])[0]
        return width, height
    except Exception:
        return None


def _inverse_deskew_bbox(
    bbox: BBox,
    angle_deg: float,
    width_px: int,
    height_px: int,
) -> BBox:
    """Approximately map an OCR box from deskewed pixels back to the raw page.

    Assumption documented for reviewers: :func:`deskew` rotates the page about
    its centre and expands the canvas, so the deskewed image is a different
    size than the original render. We do not have that intermediate size here;
    we only know the (post-deskew) ``width_px``/``height_px``. Treating the
    box as a point at the page centre and rotating it by ``-angle_deg`` is a
    first-order inverse: for the small skews this pipeline targets (< 10°) the
    induced error is sub-pixel for boxes near the centre and grows only
    linearly toward the edges. A full inverse would require the expanded canvas
    dimensions from the preprocessing step, which the deskew API does not
    currently expose; this approximation keeps coordinates bounded and
    monotonic without inventing geometry we cannot measure.
    """
    if not angle_deg:
        return bbox
    # Work in deskewed pixel space, rotate about the image centre by the
    # negative of the applied angle.
    cx = width_px / 2.0
    cy = height_px / 2.0
    rad = math.radians(-angle_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    def _rotate(x: float, y: float) -> tuple[float, float]:
        dx, dy = x - cx, y - cy
        return (cx + dx * cos_a - dy * sin_a, cy + dx * sin_a + dy * cos_a)

    x0_px, y0_px = _rotate(bbox.x0 * width_px, bbox.y0 * height_px)
    x1_px, y1_px = _rotate(bbox.x1 * width_px, bbox.y1 * height_px)
    # Re-normalise against the same canvas; clamp keeps us inside [0, 1].
    return _norm_bbox(
        min(x0_px, x1_px),
        min(y0_px, y1_px),
        max(x0_px, x1_px),
        max(y0_px, y1_px),
        width_px,
        height_px,
    )


def _layout_covers_native(
    native_elements: list[Element],
    layout_elements: list[Element],
    *,
    coverage_threshold: float = 0.6,
    adopt_threshold: float = 0.7,
) -> bool:
    """True when layout blocks spatially cover most native lines.

    Native extraction is line-granular while the layout classifier emits
    block-granular elements, so plain IoU between a line and the block that
    contains it is small by construction. The useful signal is *containment*:
    the fraction of each native line's area that lies inside some layout box.
    A native line counts as covered when containment >= ``coverage_threshold``;
    the layout result is adopted when at least ``adopt_threshold`` of the
    native lines are covered. This adopts classification (title/heading/list)
    whenever it explains the page's geometry, without requiring the block text
    to equal the concatenation of line texts.
    """
    if not native_elements or not layout_elements:
        return False

    def _intersection_area(a: BBox, b: BBox) -> float:
        ix0, iy0 = max(a.x0, b.x0), max(a.y0, b.y0)
        ix1, iy1 = min(a.x1, b.x1), min(a.y1, b.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return (ix1 - ix0) * (iy1 - iy0)

    def _area(a: BBox) -> float:
        return max(0.0, a.x1 - a.x0) * max(0.0, a.y1 - a.y0)

    covered = 0
    for nat in native_elements:
        area = _area(nat)
        if area <= 0:
            continue
        best = max(
            (_intersection_area(nat, lay) / area for lay in layout_elements),
            default=0.0,
        )
        if best >= coverage_threshold:
            covered += 1
    return covered / len(native_elements) >= adopt_threshold


def _attach_language(elements: list[Element], page_number: int) -> str | None:
    """Detect the page language and annotate each element's attributes.

    The detected page text is NOT rewritten: original OCR/native text is left
    untouched. Only ``attributes["language"]`` (and a confidence hint) are
    added. Returns the detected code (``vi``/``en``/``unknown``) or ``None``
    when detection could not run.
    """
    if not elements:
        return None
    try:
        from opendoc_ai.lang.detect import detect_language

        page_text = "\n".join(el.text for el in elements if el.text and el.text.strip())
        result = detect_language(page_text)
        code = result.get("code")
        if not code:
            return None
        for el in elements:
            el.attributes.setdefault("language", code)
            el.attributes.setdefault("language_confidence", result.get("confidence"))
        return code if code != "unknown" else None
    except Exception:
        return None


def _merge_hybrid_elements(
    native_elements: list[Element],
    ocr_elements: list[Element],
    *,
    iou_threshold: float = 0.5,
) -> list[Element]:
    """§7.2 step 6 hybrid merge: native spans + OCR only where native is absent.

    Rule: keep every native element. Add an OCR element only when it does not
    overlap any native element above ``iou_threshold`` AND its NFC-normalised
    text is not already equal to a kept native element's text. This avoids
    emitting two copies of the same region while still recovering text the
    native layer missed (e.g. stamped or scanned inserts).
    """
    import unicodedata

    def _nfc(text: str) -> str:
        return unicodedata.normalize("NFC", text).strip()

    def _iou(a: BBox, b: BBox) -> float:
        ix0, iy0 = max(a.x0, b.x0), max(a.y0, b.y0)
        ix1, iy1 = min(a.x1, b.x1), min(a.y1, b.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        inter = (ix1 - ix0) * (iy1 - iy0)
        area_a = (a.x1 - a.x0) * (a.y1 - a.y0)
        area_b = (b.x1 - b.x0) * (b.y1 - b.y0)
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0

    merged: list[Element] = list(native_elements)
    kept_text = {_nfc(el.text) for el in native_elements if el.text.strip()}
    for ocr_el in ocr_elements:
        text_key = _nfc(ocr_el.text)
        if not text_key or text_key in kept_text:
            continue
        if any(_iou(ocr_el.bbox, nat.bbox) >= iou_threshold for nat in native_elements):
            continue
        merged.append(ocr_el)
        kept_text.add(text_key)
    # Re-number reading order so it stays contiguous after the merge.
    for order, el in enumerate(merged):
        el.reading_order = order
    return merged


def _run_extra_quality_rules(document: CanonicalDocument) -> list[Warning]:
    """Run §10.2 Stage G extra rules (duplicate/reading-order/low-confidence)."""
    try:
        from opendoc_ai.quality.rules import run_extra_rules

        return run_extra_rules(document)
    except Exception:
        return []


def _extract_kie(document: CanonicalDocument) -> dict | None:
    """Optionally run KIE when ``OPENDOC_EXTRACT_SCHEMA`` is set (default off)."""
    if not os.environ.get("OPENDOC_EXTRACT_SCHEMA"):
        return None
    try:
        from opendoc_ai.extraction.kie import extract_from_document

        return extract_from_document(document)
    except Exception:
        return None


_PDF_MAGIC = b"%PDF-"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def _detect_mime(data: bytes) -> str:
    if data.startswith(_PDF_MAGIC):
        return "application/pdf"
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    return "application/octet-stream"


def _image_to_pdf_bytes(data: bytes, mime: str) -> bytes:
    """Wrap a PNG/JPEG into a single-page PDF so the rest of the pipeline runs.

    The image is placed full-bleed on a page sized to its pixel dimensions at
    72 DPI, which keeps coordinates 1:1 with pixels for the OCR path. This is
    what makes FR-001 (PNG/JPEG input) work end to end instead of producing an
    empty document.
    """
    img_doc = pymupdf.open(stream=data, filetype="png" if mime == "image/png" else "jpeg")
    try:
        rect = img_doc[0].rect
        pdf = pymupdf.open()
        page = pdf.new_page(width=rect.width or 595, height=rect.height or 842)
        page.insert_image(page.rect, stream=data)
        out = pdf.tobytes()
        pdf.close()
        return out
    finally:
        img_doc.close()


def run_pipeline(
    source: Path,
    *,
    document_id: str,
    processing_run_id: str,
    settings: Settings,
    pipeline_profile: str | None = None,
) -> PipelineResult:
    data = Path(source).read_bytes()
    # Hash the ORIGINAL bytes BEFORE any conversion (image->PDF, etc.).
    # The Document row from upload stores the original hash, so pipeline
    # must match it. Hashing after conversion would produce a different hash.
    original_sha256 = hashlib.sha256(data).hexdigest()
    started_at = datetime.now(timezone.utc)
    warnings: list[Warning] = []
    input_mime = _detect_mime(data)
    if input_mime in ("image/png", "image/jpeg"):
        # Normalize images into a one-page PDF; OCR routing then sees an
        # image-dominant page and sends it through the OCR path.
        data = _image_to_pdf_bytes(data, input_mime)

    ocr_engine = available_ocr_engine() if settings.enable_ocr else None
    if settings.enable_ocr and ocr_engine is None:
        warnings.append(
            Warning(
                code="OCR_UNAVAILABLE",
                message="No OCR engine available; scanned pages will be empty. Install pytesseract+tesseract or paddleocr.",
            )
        )

    pages: list[Page] = []
    languages: set[str] = set()
    artifacts: dict[str, bytes] = {}
    # §10.2 Stage E: record every engine/model that actually contributes to
    # this run so Processing.model_versions is never empty by construction.
    model_versions: dict[str, str] = {"native-pdf": getattr(pymupdf, "__version__", "unknown")}

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("PASSWORD_PROTECTED")
        for index in range(doc.page_count):
            pg = doc.load_page(index)
            page_number = index + 1
            decision = decide_route(pg)
            elements: list[Element] = []
            deskew_angle_deg = 0.0
            rendered = None

            if decision.route.value == "native":
                elements = _native_elements(pg, page_number)
                # Stage E: layout classification adoption. Replace native
                # elements with classified ones when they cover the same text
                # regions (spatial overlap), regardless of exact text match,
                # so type information (title/heading/list) is actually used.
                try:
                    from opendoc_ai.layout.detector import ENGINE_NAME as _LAYOUT_ENGINE
                    from opendoc_ai.layout.detector import LAYOUT_VERSION as _LAYOUT_VERSION
                    from opendoc_ai.layout.detector import to_elements as _layout_elements

                    layout_elements = _layout_elements(pg, page_number)
                    if layout_elements and _layout_covers_native(elements, layout_elements):
                        elements = layout_elements
                        model_versions[_LAYOUT_ENGINE] = _LAYOUT_VERSION
                except Exception:
                    pass  # Layout classification is optional; keep native text.
                if not elements:
                    warnings.append(
                        Warning(code="EMPTY_PAGE", message="No text extracted.", page_number=page_number)
                    )
            else:
                native_elements = _native_elements(pg, page_number)
                if ocr_engine is not None:
                    rendered = render_page(pg, dpi=settings.render_dpi)
                    # Stage D: deskew/denoise before OCR when OpenCV is present.
                    ocr_png, deskew_angle_deg = _preprocess_for_ocr(
                        rendered.png_bytes, settings
                    )
                    # Deskew expands the canvas, so ocr_png dimensions may differ
                    # from rendered dimensions. OCR coordinates are in deskewed
                    # space, so we must use the actual ocr_png dimensions for
                    # normalization and inverse deskew.
                    ocr_dims = _png_dimensions(ocr_png)
                    ocr_w, ocr_h = ocr_dims if ocr_dims else (rendered.width_px, rendered.height_px)
                    try:
                        ocr = ocr_engine.recognize(ocr_png, language=settings.ocr_language)
                        # Stage E: record OCR engine + version actually used.
                        model_versions[ocr_engine.name] = getattr(
                            ocr_engine, "version", None
                        ) or getattr(ocr, "engine_version", None) or "unknown"
                        # Normalize OCR coordinates using deskewed image dimensions.
                        elements = _ocr_elements(
                            ocr.lines, page_number, ocr_engine.name, ocr_w, ocr_h
                        )
                        if deskew_angle_deg:
                            # Invert the deskew for OCR boxes. The inverse rotation
                            # uses the same deskewed dimensions so the geometry is
                            # consistent: normalize(deskewed) -> inverse_rotate ->
                            # re-normalize(deskewed) yields bounded coordinates.
                            for el in elements:
                                el.bbox = _inverse_deskew_bbox(
                                    el.bbox,
                                    deskew_angle_deg,
                                    ocr_w,
                                    ocr_h,
                                )
                        if decision.route.value == "hybrid" and native_elements:
                            # §7.2 step 6: native spans + OCR in uncovered
                            # regions, deduped by IoU and NFC-equal text.
                            elements = _merge_hybrid_elements(native_elements, elements)
                    except Exception as exc:  # OCR failure must not kill the run
                        warnings.append(
                            Warning(
                                code="OCR_FAILED",
                                message=f"OCR failed: {type(exc).__name__}",
                                page_number=page_number,
                            )
                        )
                if not elements:
                    # fall back to native text if OCR produced nothing
                    elements = native_elements or _native_elements(pg, page_number)
                if not elements:
                    warnings.append(
                        Warning(
                            code="EMPTY_PAGE",
                            message=f"Page routed to {decision.route.value} but no text recovered.",
                            page_number=page_number,
                        )
                    )

            # Append table elements if available (guarded, additive).
            try:
                from opendoc_ai.tables.extractor import extract_tables

                table_elements = extract_tables(pg, page_number)
                if table_elements:
                    base_order = len(elements)
                    for idx, tel in enumerate(table_elements):
                        tel.reading_order = base_order + idx
                    elements.extend(table_elements)
            except Exception:
                pass  # Table extraction is optional; never break the pipeline.

            # Per-page language detection (Stage E). Attaches to attributes but
            # never rewrites the original text.
            page_language = _attach_language(elements, page_number)
            if page_language:
                languages.add(page_language)

            # Stage D: optionally persist the rendered page image.
            rendered_image_key: str | None = None
            if settings.render_page_images:
                if rendered is None:
                    try:
                        rendered = render_page(pg, dpi=settings.render_dpi)
                    except Exception:
                        rendered = None
                if rendered is not None:
                    # Distinct artifact_type per page so the worker's
                    # upsert-by-(run_id, artifact_type) never overwrites one
                    # page with another.
                    page_artifact = f"page_image_p{page_number:04d}"
                    rendered_image_key = f"runs/{processing_run_id}/{page_artifact}"
                    artifacts[page_artifact] = rendered.png_bytes

            pages.append(
                Page(
                    page_number=page_number,
                    width=pg.rect.width,
                    height=pg.rect.height,
                    bbox_reference="crop_box",
                    applied_rotation_deg=int(pg.rotation),
                    deskew_angle_deg=deskew_angle_deg,
                    render_dpi=rendered.dpi if rendered is not None else None,
                    rendered_image_key=rendered_image_key,
                    elements=elements,
                )
            )

    completed_at = datetime.now(timezone.utc)
    document = CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id=document_id,
            source_name=Path(source).name,
            mime_type=input_mime,
            sha256=original_sha256,
            page_count=len(pages),
            languages=sorted(languages),
        ),
        processing=Processing(
            processing_run_id=processing_run_id,
            engine="pipeline",
            engine_version="0.1.0",
            pipeline_profile=pipeline_profile or settings.default_pipeline_profile,
            model_versions=model_versions,
            started_at=started_at,
            completed_at=completed_at,
        ),
        pages=pages,
        warnings=warnings,
        artifacts=[],
    )
    # Stage G: append the pure extra rules (duplicate text, ambiguous reading
    # order, low OCR confidence) BEFORE the quality report is computed, so the
    # report can escalate to review_required from their warnings.
    document.warnings = list(document.warnings) + _run_extra_quality_rules(document)

    quality = run_quality_checks(document)
    document.warnings = quality.warnings

    # Optional KIE (default off; opt-in via OPENDOC_EXTRACT_SCHEMA).
    kie_result = _extract_kie(document)

    # WIRE-1: optional LLM extraction gate. Feature-flagged by
    # settings.llm_provider — when unset the gate returns None and nothing
    # changes. The gate itself never raises, and we still guard the call so
    # an LLM failure can never fail the run.
    llm_result: dict | None = None
    try:
        from opendoc_ai.extraction.llm_gate import maybe_llm_extract

        llm_result = maybe_llm_extract(settings, document, kie_result)
    except Exception:
        llm_result = None

    if llm_result is not None:
        # Merge dict (success or in-gate error status): keep a dedicated
        # artifact for audit, and fold it into ``extraction`` so consumers
        # see rule-based values plus LLM gap-fills (llm_gate merge rules).
        artifacts["extraction_llm"] = json.dumps(
            llm_result, ensure_ascii=False, indent=2
        ).encode("utf-8")
        artifacts["extraction"] = json.dumps(
            llm_result, ensure_ascii=False, indent=2
        ).encode("utf-8")
    elif kie_result is not None:
        artifacts["extraction"] = json.dumps(
            kie_result, ensure_ascii=False, indent=2
        ).encode("utf-8")

    artifacts["canonical_document"] = document.model_dump_json(indent=2).encode("utf-8")
    artifacts["manifest"] = json.dumps(
        {
            "schema_version": document.schema_version,
            "processing_run_id": processing_run_id,
            "engine": document.processing.engine,
            "engine_version": document.processing.engine_version,
            "pipeline_profile": document.processing.pipeline_profile,
            "input_sha256": document.document.sha256,
            "quality_status": quality.status,
            "metrics": quality.metrics,
        },
        indent=2,
    ).encode("utf-8")

    from opendoc_ai.export.markdown import to_markdown

    artifacts["markdown"] = to_markdown(document).encode("utf-8")

    return PipelineResult(document=document, quality=quality, artifacts=artifacts)
