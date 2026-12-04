"""Heuristic layout classifier for native PDF pages (Master Plan §8).

The detector is intentionally *cheap and explainable*: it reads the structured
text output of PyMuPDF (``page.get_text("dict")``) and infers a coarse region
type for every block from four signals only:

* font size, relative to the page's estimated body size,
* boldness (span flags + font name),
* vertical position (header / footer bands),
* block geometry (line count, span count, horizontal gaps, image blocks).

It never runs a model.  Optional table detection uses ``page.find_tables`` when
the installed PyMuPDF build exposes it; otherwise a pure geometry fallback is
used.  Everything degrades to ``paragraph`` rather than raising.

Public API
----------
``classify_blocks(page)``
    -> ``list[dict]`` with keys ``type, text, bbox (pymupdf.Rect), font_size,
    bold``.  Bounding boxes are expressed in the *rotated* page frame (the same
    frame as ``page.rect``), i.e. the page rotation matrix has been applied.

``to_elements(page, page_number)``
    -> ``list[Element]`` in the canonical schema, with a normalized ``[0, 1]``
    bbox and ``provenance.engine == "layout-heuristic"``.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

import pymupdf

from opendoc_ai.schemas import BBox, Confidence, Element, ElementType, Provenance

ENGINE_NAME = "layout-heuristic"
LAYOUT_VERSION = "1.0"

# Fraction of the page height treated as the header / footer band.
HEADER_BAND = 0.09
FOOTER_BAND = 0.90

# Relative font-size thresholds, expressed as multiples of the body size.
TITLE_RATIO = 1.5
HEADING_RATIO = 1.12
SMALL_RATIO = 1.25

# Bold flag bit in PyMuPDF span flags (span is rendered with a bold font).
_BOLD_FLAG = 16

_BOLD_FONT_HINTS = ("bold", "black", "heavy", "semibold", "demi", "extrabold")

_LIST_RE = re.compile(
    r"^(?:"
    r"[•·▪◦‣∙※➤►\-–—*]"          # bullet glyphs / dashes
    r"|\(?\d{1,3}[.)]"              # 1.  2)  12.
    r"|\(?[a-zA-Z][.)]"             # a.  b)
    r"|\(?[ivxlcdmIVXLCDM]{1,6}[.)]"  # i.  iv)
    r")\s+"
)

_CAPTION_RE = re.compile(
    r"^(?:figure|fig\.?|table|hình|bảng|ảnh|biểu\s*đồ|sơ\s*đồ)\s*"
    r"[0-9ivxlcdmIVXLCDM]+",
    re.IGNORECASE,
)

_PAGE_NUMBER_RE = re.compile(
    r"^(?:page\s+)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?$"
    r"|^[-–—]\s*\d{1,4}\s*[-–—]$"
    r"|^page\s+\d{1,4}\s+of\s+\d{1,4}$",
    re.IGNORECASE,
)

_ALLOWED_TYPES = {t.value for t in ElementType}


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------
def _is_bold_span(span: dict[str, Any]) -> bool:
    if int(span.get("flags", 0)) & _BOLD_FLAG:
        return True
    font = str(span.get("font", "")).lower()
    return any(hint in font for hint in _BOLD_FONT_HINTS)


def _rotated_rect(page: pymupdf.Page, bbox: Any) -> pymupdf.Rect:
    """Return ``bbox`` mapped into the rotated page frame (``page.rect``)."""
    rect = pymupdf.Rect(bbox)
    try:
        return rect * page.rotation_matrix
    except Exception:  # pragma: no cover - defensive for exotic pages
        return rect


def _collect_text_style(block: dict[str, Any]) -> tuple[str, float, bool, int, int]:
    """Return ``(text, font_size, bold, line_count, max_spans_per_line)``."""
    line_texts: list[str] = []
    total_chars = 0
    bold_chars = 0
    sizes: list[float] = []
    max_spans = 0

    for line in block.get("lines", []):
        spans = line.get("spans", [])
        max_spans = max(max_spans, len(spans))
        chunk = "".join(str(span.get("text", "")) for span in spans)
        line_texts.append(chunk)
        bold = False
        for span in spans:
            span_text = str(span.get("text", ""))
            visible = len(span_text.strip())
            if not visible:
                continue
            total_chars += visible
            size = float(span.get("size", 0.0) or 0.0)
            if size > 0:
                sizes.append(size)
            span_bold = _is_bold_span(span)
            if span_bold:
                bold_chars += visible
                bold = True

    text = "\n".join(line_texts).strip()
    font_size = round(max(sizes), 2) if sizes else 0.0
    is_bold = total_chars > 0 and bold_chars / total_chars >= 0.5
    return text, font_size, is_bold, len(line_texts), max_spans


def _looks_like_table_geometry(
    line_count: int, max_spans: int, rect: pymupdf.Rect, body_size: float
) -> bool:
    """Secondary, dependency-free table cue: several wide, multi-span lines."""
    if line_count < 2 or max_spans < 3:
        return False
    if body_size <= 0:
        return False
    # A table block is usually wide relative to its height and densely packed
    # with spans.  Keep this conservative to avoid eating normal paragraphs.
    if rect.height <= 0:
        return False
    return rect.width / max(rect.height, 1.0) > 2.0


def _table_rects(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """Best-effort table rectangles via PyMuPDF's built-in table finder."""
    finder = getattr(page, "find_tables", None)
    if finder is None:
        return []
    try:
        found = finder()
    except Exception:  # pragma: no cover - depends on PyMuPDF build
        return []
    rects: list[pymupdf.Rect] = []
    for table in getattr(found, "tables", []) or []:
        try:
            rects.append(_rotated_rect(page, table.bbox))
        except Exception:  # pragma: no cover
            continue
    return rects


def _overlaps_table(rect: pymupdf.Rect, tables: list[pymupdf.Rect]) -> bool:
    if not tables or rect.is_empty:
        return False
    area = abs(rect)
    if area <= 0:
        return False
    for table in tables:
        inter = rect & table
        if not inter.is_empty and abs(inter) / area >= 0.5:
            return True
    return False


def _body_font_size(records: list[dict[str, Any]]) -> float:
    """Estimate the page body size as the char-weighted modal font size."""
    weights: dict[float, int] = {}
    for record in records:
        if record["type"] == "figure":
            continue
        size = round(float(record["font_size"]) * 2.0) / 2.0
        if size <= 0:
            continue
        weights[size] = weights.get(size, 0) + max(1, len(record["text"]))
    if not weights:
        return 12.0
    # Highest weight wins; ties resolve to the smaller size.
    return max(weights.items(), key=lambda item: (item[1], -item[0]))[0]


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, value))


def _normalize(rect: pymupdf.Rect, width: float, height: float) -> BBox:
    return BBox(
        x0=_clamp(rect.x0 / width) if width else 0.0,
        y0=_clamp(rect.y0 / height) if height else 0.0,
        x1=_clamp(rect.x1 / width) if width else 0.0,
        y1=_clamp(rect.y1 / height) if height else 0.0,
    )


# ---------------------------------------------------------------------------
# Raw extraction
# ---------------------------------------------------------------------------
def _raw_records(page: pymupdf.Page) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        block_type = block.get("type")
        if block_type == 1:  # image block
            rect = _rotated_rect(page, block.get("bbox", (0, 0, 0, 0)))
            records.append(
                {
                    "type": "figure",
                    "text": "",
                    "rect": rect,
                    "font_size": 0.0,
                    "bold": False,
                    "line_count": 0,
                    "max_spans": 0,
                    "is_image": True,
                }
            )
            continue
        if block_type != 0:
            continue

        text, font_size, bold, line_count, max_spans = _collect_text_style(block)
        if not text:
            continue
        rect = _rotated_rect(page, block.get("bbox", (0, 0, 0, 0)))
        records.append(
            {
                "type": "paragraph",  # provisional, refined below
                "text": text,
                "rect": rect,
                "font_size": font_size,
                "bold": bold,
                "line_count": line_count,
                "max_spans": max_spans,
                "is_image": False,
            }
        )
    return records


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def classify_blocks(page: pymupdf.Page) -> list[dict[str, Any]]:
    """Classify every text/image block on ``page`` into a coarse layout type.

    Returns dicts with exactly the keys ``type``, ``text``, ``bbox`` (a
    :class:`pymupdf.Rect` in the rotated page frame), ``font_size`` and
    ``bold``.  The list is ordered by a top-to-bottom, left-to-right reading
    order.
    """
    records = _raw_records(page)
    if not records:
        return []

    page_height = float(page.rect.height) or 1.0
    body_size = _body_font_size(records)
    table_rects = _table_rects(page)

    header_y = page_height * HEADER_BAND
    footer_y = page_height * FOOTER_BAND

    # First pass: the unambiguous positional / structural types.
    for record in records:
        if record["is_image"]:
            continue
        rect: pymupdf.Rect = record["rect"]
        text: str = record["text"]
        size: float = record["font_size"]
        small = body_size <= 0 or size <= body_size * SMALL_RATIO

        if _overlaps_table(rect, table_rects) or _looks_like_table_geometry(
            record["line_count"], record["max_spans"], rect, body_size
        ):
            record["type"] = "table"
            continue

        # Page numbers live in the top or bottom band and are numeric.
        in_band = rect.y1 <= header_y or rect.y0 >= footer_y
        if in_band and small and _PAGE_NUMBER_RE.match(text):
            record["type"] = "page_number"
            continue

        if rect.y1 <= header_y and small:
            record["type"] = "header"
            continue
        if rect.y0 >= footer_y and small:
            record["type"] = "footer"
            continue

        if _CAPTION_RE.match(text):
            record["type"] = "caption"
            continue

        if size <= body_size * 1.2 and _LIST_RE.match(text):
            record["type"] = "list_item"
            continue

    # Second pass: headings.  Candidates are blocks that are clearly larger
    # than the body or are short bold lines.
    candidates: list[dict[str, Any]] = []
    for record in records:
        if record["is_image"] or record["type"] != "paragraph":
            continue
        size = float(record["font_size"])
        short = len(record["text"]) <= 120 and record["line_count"] <= 3
        heading_like = size >= body_size * HEADING_RATIO or (
            record["bold"]
            and size >= body_size * 0.95
            and short
            and record["text"].isupper()
        )
        if heading_like:
            candidates.append(record)

    candidates.sort(key=lambda r: (-r["font_size"], r["rect"].y0))

    text_blocks = [r for r in records if not r["is_image"]]
    lone_block = len(text_blocks) == 1

    title_record: dict[str, Any] | None = None
    for record in candidates:
        if lone_block or (
            record["font_size"] >= body_size * TITLE_RATIO
            and record["rect"].y0 <= page_height * 0.45
        ):
            title_record = record
            break

    for record in candidates:
        record["type"] = "title" if record is title_record else "section_heading"

    # A single bold / ALL-CAPS block on a sparse page reads as a title.
    if title_record is None and lone_block:
        only = text_blocks[0]
        if only["bold"] or only["text"].isupper():
            only["type"] = "title"
        elif only["font_size"] >= body_size * TITLE_RATIO:
            only["type"] = "title"

    # Anything still "paragraph" but heading-like and not promoted stays as-is.

    records.sort(key=lambda r: (round(r["rect"].y0, 1), round(r["rect"].x0, 1)))

    return [
        {
            "type": record["type"] if record["type"] in _ALLOWED_TYPES else "unknown",
            "text": record["text"],
            "bbox": record["rect"],
            "font_size": float(record["font_size"]),
            "bold": bool(record["bold"]),
        }
        for record in records
    ]


def to_elements(page: pymupdf.Page, page_number: int) -> list[Element]:
    """Convert ``page`` into canonical :class:`Element` instances.

    Bounding boxes are normalized to ``[0, 1]`` using the rotated CropBox
    dimensions (``page.rect``), matching the pipeline's ``_norm_bbox`` helper.
    """
    width = float(page.rect.width) or 1.0
    height = float(page.rect.height) or 1.0

    elements: list[Element] = []
    for index, block in enumerate(classify_blocks(page)):
        rect: pymupdf.Rect = block["bbox"]
        element_type = ElementType(block["type"])
        if not block["text"] and element_type is not ElementType.figure:
            continue
        elements.append(
            Element(
                id=f"p{page_number}_l{index:03d}",
                type=element_type,
                text=block["text"],
                reading_order=len(elements),
                bbox=_normalize(rect, width, height),
                confidence=Confidence(value=None, kind="heuristic", calibrated=False),
                provenance=Provenance(
                    engine=ENGINE_NAME,
                    model=None,
                    page_number=page_number,
                ),
                attributes={
                    "font_size": block["font_size"],
                    "bold": block["bold"],
                },
            )
        )
    return elements


__all__ = ["classify_blocks", "to_elements", "ENGINE_NAME", "LAYOUT_VERSION"]
