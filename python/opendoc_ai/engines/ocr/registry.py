"""OCR engine selection. Prefer an available engine; never crash if none."""

from __future__ import annotations

from opendoc_ai.engines.ocr.base import OcrEngine


def _candidates() -> list[OcrEngine]:
    from opendoc_ai.engines.ocr.paddle import PaddleOcrEngine
    from opendoc_ai.engines.ocr.tesseract import TesseractOcrEngine

    return [PaddleOcrEngine(), TesseractOcrEngine()]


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
