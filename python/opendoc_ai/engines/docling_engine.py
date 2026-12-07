"""Docling adapter (optional).

Docling is the baseline engine in the Master Plan. It is import-guarded so the
project runs without the heavy dependency; install ``docling`` to enable it.
Converts Docling's document model into the canonical schema.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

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


def available() -> bool:
    try:
        import docling  # noqa: F401

        return True
    except Exception:
        return False


class DoclingEngine:
    name = "docling"
    version = "unknown"

    def __init__(self) -> None:
        if not available():
            raise RuntimeError("Docling is not installed. `pip install docling` to enable.")
        from docling.document_converter import DocumentConverter

        self._converter = DocumentConverter()

    @staticmethod
    def _read_page_dimensions(source: Path) -> dict[int, tuple[float, float]]:
        """Read page width/height for the source document.

        PDFs: the rotated CropBox size in points, exactly like
        ``native_pdf.py`` sets ``Page.width``/``Page.height`` (the canonical
        frame every bbox must be denormalizable against). Images: the pixel
        dimensions of the image itself — the frame docling's bboxes use for
        image inputs. Returns ``{page_number: (width, height)}``; empty when
        the source is neither a PDF nor an image (e.g. docx/html), in which
        case callers should fall back to docling's own page records.
        """
        data = source.read_bytes()
        dims: dict[int, tuple[float, float]] = {}

        # Branch on the magic bytes: given filetype="pdf" PyMuPDF will happily
        # "open" a PNG and report points (pixels * 72/96), which is NOT the
        # pixel frame docling uses for image inputs.
        if b"%PDF-" in data[:1024]:
            import pymupdf

            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                for page_index in range(pdf.page_count):
                    rect = pdf.load_page(page_index).rect
                    dims[page_index + 1] = (float(rect.width), float(rect.height))
            return dims

        try:
            import io

            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                dims[1] = (float(im.width), float(im.height))
        except Exception:
            pass
        return dims

    @staticmethod
    def _docling_page_dimensions(doc) -> dict[int, tuple[float, float]]:
        """Page frame docling recorded for provenance bboxes, if any."""
        dims: dict[int, tuple[float, float]] = {}
        for number, docling_page in (getattr(doc, "pages", None) or {}).items():
            size = getattr(docling_page, "size", None)
            width = float(getattr(size, "width", 0.0) or 0.0)
            height = float(getattr(size, "height", 0.0) or 0.0)
            if width > 0 and height > 0:
                dims[int(number)] = (width, height)
        return dims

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
        result = self._converter.convert(str(source))
        doc = result.document

        # Page dimensions must never be 0.0: bboxes are emitted in pixel/page
        # space, so downstream code needs a real frame to denormalize against.
        # Prefer the source page (same contract as native_pdf.py), fall back
        # to the page frame docling itself recorded.
        page_dims = self._read_page_dimensions(source)
        for number, dims in self._docling_page_dimensions(doc).items():
            page_dims.setdefault(number, dims)

        # Docling exposes pages with a size and iterates text items.
        pages: dict[int, Page] = {}
        elements_by_page: dict[int, list[Element]] = {}
        counters: dict[int, int] = {}

        def page_for(number: int) -> Page:
            if number not in pages:
                width, height = page_dims.get(number, (0.0, 0.0))
                pages[number] = Page(
                    page_number=number,
                    width=width,
                    height=height,
                    bbox_reference="crop_box",
                )
            return pages[number]

        for item, level in doc.iterate_items():
            prov = getattr(item, "prov", None)
            page_no = 1
            bbox = None
            if prov:
                page_no = getattr(prov[0], "page_no", 1) or 1
                b = getattr(prov[0], "bbox", None)
                if b is not None:
                    bbox = BBox(
                        x0=float(b.l),
                        y0=float(b.t),
                        x1=float(b.r),
                        y1=float(b.b),
                        coordinate_space="page_points_top_left",
                    )
            page_for(page_no)
            text = getattr(item, "text", "") or ""
            label = str(getattr(item, "label", "paragraph")).lower()
            if "table" in label:
                el_type = ElementType.table
            elif "title" in label or "heading" in label:
                el_type = ElementType.section_heading
            elif "list" in label:
                el_type = ElementType.list_item
            else:
                el_type = ElementType.paragraph
            if not text.strip():
                continue
            idx = counters.get(page_no, 0)
            counters[page_no] = idx + 1
            elements_by_page.setdefault(page_no, []).append(
                Element(
                    id=f"p{page_no}_d{idx:03d}",
                    type=el_type,
                    text=text,
                    reading_order=idx,
                    bbox=bbox
                    or BBox(x0=0, y0=0, x1=1, y1=1, coordinate_space="normalized_0_1"),
                    provenance=Provenance(engine=self.name, page_number=page_no),
                )
            )

        for number, page in pages.items():
            page.elements = elements_by_page.get(number, [])

        completed_at = datetime.now(timezone.utc)
        return CanonicalDocument(
            document=DocumentMeta(
                id=document_id,
                source_name=source.name,
                mime_type="application/pdf",
                sha256=hashlib.sha256(data).hexdigest(),
                page_count=len(pages) or 1,
            ),
            processing=Processing(
                processing_run_id=processing_run_id,
                engine=self.name,
                engine_version=self.version,
                started_at=started_at,
                completed_at=completed_at,
            ),
            pages=[pages[k] for k in sorted(pages)],
        )
