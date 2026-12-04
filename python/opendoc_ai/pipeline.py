"""Document processing pipeline (Master Plan §10).

Orchestrates: load bytes -> per-page route -> native parse / OCR -> quality ->
artifacts. The pipeline is engine-agnostic; adapters live under ``engines``.
"""

from __future__ import annotations

import hashlib
import json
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


def run_pipeline(
    source: Path,
    *,
    document_id: str,
    processing_run_id: str,
    settings: Settings,
    pipeline_profile: str | None = None,
) -> PipelineResult:
    data = Path(source).read_bytes()
    started_at = datetime.now(timezone.utc)
    warnings: list[Warning] = []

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

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("PASSWORD_PROTECTED")
        for index in range(doc.page_count):
            pg = doc.load_page(index)
            page_number = index + 1
            decision = decide_route(pg)
            elements: list[Element] = []

            if decision.route.value == "native":
                elements = _native_elements(pg, page_number)
                # Optional typed layout classification (guarded).  Only adopt the
                # classified elements when they preserve the native text, so no
                # extracted content is ever lost by the heuristic.
                try:
                    from opendoc_ai.layout.detector import to_elements as _layout_elements

                    layout_elements = _layout_elements(pg, page_number)
                    if layout_elements and _same_text(elements, layout_elements):
                        elements = layout_elements
                except Exception:
                    pass  # Layout classification is optional; keep native text.
                if not elements:
                    warnings.append(
                        Warning(code="EMPTY_PAGE", message="No text extracted.", page_number=page_number)
                    )
            else:
                if ocr_engine is not None:
                    rendered = render_page(pg, dpi=settings.render_dpi)
                    try:
                        ocr = ocr_engine.recognize(rendered.png_bytes, language=settings.ocr_language)
                        elements = _ocr_elements(
                            ocr.lines, page_number, ocr_engine.name, rendered.width_px, rendered.height_px
                        )
                    except Exception as exc:  # OCR failure must not kill the run
                        warnings.append(
                            Warning(
                                code="OCR_FAILED",
                                message=f"OCR failed: {type(exc).__name__}",
                                page_number=page_number,
                            )
                        )
                elif decision.route.value == "native":
                    pass
                if not elements:
                    # fall back to native text if OCR produced nothing
                    elements = _native_elements(pg, page_number)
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

            for el in elements:
                languages.add("vi" if any(c in el.text.lower() for c in "ăâđêôơư") else "en")

            pages.append(
                Page(
                    page_number=page_number,
                    width=pg.rect.width,
                    height=pg.rect.height,
                    bbox_reference="crop_box",
                    applied_rotation_deg=int(pg.rotation),
                    deskew_angle_deg=0.0,
                    elements=elements,
                )
            )

    completed_at = datetime.now(timezone.utc)
    document = CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id=document_id,
            source_name=Path(source).name,
            mime_type="application/pdf",
            sha256=hashlib.sha256(data).hexdigest(),
            page_count=len(pages),
            languages=sorted(languages),
        ),
        processing=Processing(
            processing_run_id=processing_run_id,
            engine="pipeline",
            engine_version="0.1.0",
            pipeline_profile=pipeline_profile or settings.default_pipeline_profile,
            started_at=started_at,
            completed_at=completed_at,
        ),
        pages=pages,
        warnings=warnings,
        artifacts=[],
    )
    quality = run_quality_checks(document)
    document.warnings = quality.warnings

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
