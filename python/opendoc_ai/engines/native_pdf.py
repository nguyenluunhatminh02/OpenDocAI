"""Native (born-digital) PDF engine backed by PyMuPDF.

This engine extracts the existing text layer. It does NOT do OCR.

Coordinate rule (see Master Plan §11.3/§11.4): PyMuPDF returns text bboxes in
the *unrotated* page frame, while ``page.rect`` is the *rotated* CropBox. We
apply ``page.rotation_matrix`` and then normalize by ``page.rect`` size, so
every bbox in the output is in the single canonical frame.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pymupdf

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

engine_name = "native-pdf"
engine_version = "0.1.0"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _detect_languages(text: str) -> list[str]:
    """Cheap heuristic only. Real language ID is P2 (Master Plan FR-111)."""
    vietnamese_chars = set(
        "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ"
    )
    lowered = text.lower()
    if any(ch in vietnamese_chars for ch in lowered):
        return ["vi"]
    if text.strip():
        return ["en"]
    return []


def _bbox_from_rect(rect: pymupdf.Rect, page: pymupdf.Page) -> BBox:
    """Convert a PyMuPDF text rect into the canonical normalized frame."""
    rotated = pymupdf.Rect(rect) * page.rotation_matrix
    w, h = page.rect.width, page.rect.height
    if w <= 0 or h <= 0:
        raise ValueError("page has non-positive dimensions")

    def clamp(v: float) -> float:
        return min(1.0, max(0.0, v))

    return BBox(
        x0=clamp(rotated.x0 / w),
        y0=clamp(rotated.y0 / h),
        x1=clamp(rotated.x1 / w),
        y1=clamp(rotated.y1 / h),
    )


class NativePdfEngine:
    name = engine_name
    version = engine_version

    def process(
        self,
        source: Path,
        *,
        document_id: str,
        processing_run_id: str,
        options: dict | None = None,
    ) -> CanonicalDocument:
        source = Path(source)
        data = source.read_bytes()
        started_at = datetime.now(timezone.utc)
        warnings: list[Warning] = []

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            pages: list[Page] = []
            all_text: list[str] = []

            for page_index in range(doc.page_count):
                pg = doc.load_page(page_index)
                page_number = page_index + 1
                dict_blocks = pg.get_text("dict")["blocks"]

                elements: list[Element] = []
                text_rects: list[pymupdf.Rect] = []
                order = 0

                for block in dict_blocks:
                    if block.get("type") != 0:  # 0 == text block
                        continue
                    for line in block.get("lines", []):
                        spans = line.get("spans", [])
                        text = "".join(span.get("text", "") for span in spans).strip()
                        if not text:
                            continue
                        line_rect = pymupdf.Rect(line["bbox"])
                        text_rects.append(line_rect)
                        elements.append(
                            Element(
                                id=f"p{page_number}_b{order:03d}",
                                type=ElementType.paragraph,
                                text=text,
                                reading_order=order,
                                bbox=_bbox_from_rect(line_rect, pg),
                                confidence=Confidence(
                                    value=None, kind="engine_score", calibrated=False
                                ),
                                provenance=Provenance(
                                    engine=engine_name,
                                    model=None,
                                    page_number=page_number,
                                    source_region_id=None,
                                ),
                            )
                        )
                        order += 1
                        all_text.append(text)

                if not elements:
                    warnings.append(
                        Warning(
                            code="EMPTY_PAGE",
                            message="No native text found on this page.",
                            page_number=page_number,
                        )
                    )
                else:
                    page_area = pg.rect.width * pg.rect.height
                    text_area = sum(r.width * r.height for r in text_rects)
                    coverage = text_area / page_area if page_area else 0.0
                    if coverage < 0.02:
                        warnings.append(
                            Warning(
                                code="LOW_TEXT_COVERAGE",
                                message=f"Native text covers only {coverage:.1%} of the page; may need OCR.",
                                page_number=page_number,
                            )
                        )

                pages.append(
                    Page(
                        page_number=page_number,
                        width=pg.rect.width,
                        height=pg.rect.height,
                        bbox_reference="crop_box",
                        rendered_image_key=None,
                        render_dpi=None,
                        applied_rotation_deg=int(pg.rotation),
                        deskew_angle_deg=0.0,
                        elements=elements,
                    )
                )

        completed_at = datetime.now(timezone.utc)
        return CanonicalDocument(
            schema_version="1.0",
            document=DocumentMeta(
                id=document_id,
                source_name=source.name,
                mime_type="application/pdf",
                sha256=_sha256(data),
                page_count=len(pages),
                languages=_detect_languages("\n".join(all_text)),
            ),
            processing=Processing(
                processing_run_id=processing_run_id,
                engine=engine_name,
                engine_version=engine_version,
                pipeline_profile=(options or {}).get("pipeline_profile", "balanced-v1"),
                model_versions={},
                started_at=started_at,
                completed_at=completed_at,
            ),
            pages=pages,
            warnings=warnings,
            artifacts=[],
        )
