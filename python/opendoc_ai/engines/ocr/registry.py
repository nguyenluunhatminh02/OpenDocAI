"""OCR engine selection. Prefer an available engine; never crash if none."""

from __future__ import annotations

from opendoc_ai.engines.ocr.base import OcrEngine


def _candidates() -> list[OcrEngine]:
    from opendoc_ai.engines.ocr.paddle import PaddleOcrEngine
    from opendoc_ai.engines.ocr.tesseract import TesseractOcrEngine
    from opendoc_ai.engines.ocr.rapid import RapidOcrEngine
    from opendoc_ai.engines.ocr.easyocr import EasyOcrEngine

    # Order matters: prefer engines with better Vietnamese diacritic support
    # when available. PaddleOCR (when installed with vi model) and EasyOCR
    # both handle Vietnamese well; RapidOCR is the CPU-only fallback with
    # weaker diacritic coverage; Tesseract is the classic baseline.
    return [PaddleOcrEngine(), EasyOcrEngine(), TesseractOcrEngine(), RapidOcrEngine()]


def available_ocr_engine(preferred: str | None = None) -> OcrEngine | None:
    engines = _candidates()
    if preferred:
        for engine in engines:
            if engine.name == preferred and engine.available:
                return engine
    for engine in engines:
        if engine.available:
            return engine
    return None


def get_ocr_engine(name: str) -> OcrEngine | None:
    for engine in _candidates():
        if engine.name == name and engine.available:
            return engine
    return None
