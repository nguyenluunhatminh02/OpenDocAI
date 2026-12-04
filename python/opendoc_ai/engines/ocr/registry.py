"""OCR engine selection. Prefer an available engine; never crash if none."""

from __future__ import annotations

from opendoc_ai.engines.ocr.base import OcrEngine


def _candidates() -> list[OcrEngine]:
    from opendoc_ai.engines.ocr.paddle import PaddleOcrEngine
    from opendoc_ai.engines.ocr.easyocr import EasyOcrEngine
    from opendoc_ai.engines.ocr.tesseract import TesseractOcrEngine
    from opendoc_ai.engines.ocr.rapid import RapidOcrEngine

    # Order matters. Benchmark on 10 synthetic Vietnamese documents (DejaVu
    # Sans, 200 DPI, 2026-12-04):
    #   PaddleOCR 3.8 PP-OCRv6 vi: CER 7.8%, WER 33.4%, ~39s/page
    #   EasyOCR vi+en:             CER 14.7%, WER 20.3%, ~17s/page
    # PaddleOCR has nearly half the character error rate; EasyOCR preserves
    # word boundaries better. For Vietnamese-first quality, PaddleOCR wins.
    # Tesseract/RapidOCR are last-resort fallbacks.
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
