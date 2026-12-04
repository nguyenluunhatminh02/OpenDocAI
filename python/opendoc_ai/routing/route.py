"""Per-page routing: native text vs OCR (Master Plan §7.2, §10.2 Stage C).

The heuristic is deliberately simple and *measurable*. Thresholds live in one
place so they can be tuned by benchmark. Crucially, it detects pages that carry
an invisible pre-baked OCR text layer (PDF text rendering mode 3 / OCR fonts)
and treats them as suspect, because counting characters would otherwise pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import pymupdf


class PageRoute(str, Enum):
    native = "native"
    ocr = "ocr"
    hybrid = "hybrid"


@dataclass(frozen=True)
class RouteSignals:
    chars: int
    text_area_ratio: float
    image_area_ratio: float
    invisible_text_suspected: bool
    garbled_suspected: bool


@dataclass(frozen=True)
class RouteDecision:
    route: PageRoute
    signals: RouteSignals
    reason: str


def _text_area_ratio(page: pymupdf.Page, blocks: list[dict]) -> float:
    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        return 0.0
    area = 0.0
    for block in blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            rect = pymupdf.Rect(line["bbox"])
            area += rect.width * rect.height
    return min(1.0, area / page_area)


def _image_area_ratio(page: pymupdf.Page) -> float:
    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        return 0.0
    infos = page.get_image_info()
    area = 0.0
    for info in infos:
        rect = pymupdf.Rect(info["bbox"])
        area += max(0.0, rect.width * rect.height)
    return min(1.0, area / page_area)


def detect_invisible_text_layer(page: pymupdf.Page) -> bool:
    """Detect a text layer that is present but invisible (Tr 3 / OCR font).

    PyMuPDF exposes spans with ``alpha`` and ``color``; a full-page text layer
    whose glyphs render transparent (alpha 0) is a classic pre-baked OCR layer.
    We also treat a page whose text font names look like OCR output as suspect.
    """
    dict_blocks = page.get_text("dict")["blocks"]
    total = 0
    invisible = 0
    ocr_font = False
    for block in dict_blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = (span.get("text") or "").strip()
                if not text:
                    continue
                total += len(text)
                if span.get("alpha", 255) == 0:
                    invisible += len(text)
                font = (span.get("font") or "").lower()
                if any(marker in font for marker in ("ocr", "ocrm", "hidden")):
                    ocr_font = True
    if total == 0:
        return False
    return ocr_font or (invisible / total) > 0.5


def _garbled(text: str) -> bool:
    if not text:
        return False
    printable = sum(1 for ch in text if ch.isprintable() or ch.isspace())
    replacement = text.count("�")
    return (printable / len(text)) < 0.6 or replacement > len(text) * 0.05


def decide_route(
    page: pymupdf.Page,
    *,
    min_chars: int = 20,
    low_text_ratio: float = 0.01,
    high_image_ratio: float = 0.6,
) -> RouteDecision:
    blocks = page.get_text("dict")["blocks"]
    text = page.get_text("text")
    chars = len(text.strip())
    text_ratio = _text_area_ratio(page, blocks)
    image_ratio = _image_area_ratio(page)
    invisible = detect_invisible_text_layer(page)
    garbled = _garbled(text)

    signals = RouteSignals(
        chars=chars,
        text_area_ratio=round(text_ratio, 4),
        image_area_ratio=round(image_ratio, 4),
        invisible_text_suspected=invisible,
        garbled_suspected=garbled,
    )

    if chars == 0:
        return RouteDecision(PageRoute.ocr, signals, "no_text_layer")

    if invisible:
        return RouteDecision(PageRoute.ocr, signals, "invisible_ocr_text_layer")

    if garbled:
        return RouteDecision(PageRoute.ocr, signals, "garbled_text")

    if chars < min_chars or text_ratio < low_text_ratio:
        if image_ratio >= high_image_ratio:
            return RouteDecision(PageRoute.ocr, signals, "image_dominant_low_text")
        return RouteDecision(PageRoute.hybrid, signals, "sparse_text_with_visuals")

    if image_ratio >= high_image_ratio and text_ratio < 0.1:
        return RouteDecision(PageRoute.hybrid, signals, "mixed_text_and_image")

    return RouteDecision(PageRoute.native, signals, "native_text_ok")
