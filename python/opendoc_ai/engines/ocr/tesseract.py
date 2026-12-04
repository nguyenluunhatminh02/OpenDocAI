"""Tesseract OCR adapter (optional).

Tesseract is a mature, CPU-only baseline. The adapter is guarded: if the
``tesseract`` binary or ``pytesseract`` package is missing, ``available`` is
False and the pipeline degrades gracefully with a warning.
"""

from __future__ import annotations

import io
import shutil

from opendoc_ai.engines.ocr.base import OcrLine, OcrResult


def _find_binary() -> str | None:
    return shutil.which("tesseract")


class TesseractOcrEngine:
    name = "tesseract"
    version = "5.x"

    def __init__(self) -> None:
        self._binary = _find_binary()
        try:
            import pytesseract  # noqa: F401
            import PIL  # noqa: F401
            self._pytesseract = True
        except Exception:
            self._pytesseract = False
        self.available = bool(self._binary) and self._pytesseract

    def recognize(self, png_bytes: bytes, *, language: str = "vie+eng") -> OcrResult:
        if not self.available:
            raise RuntimeError("Tesseract is not available in this environment.")
        import pytesseract
        from PIL import Image

        image = Image.open(io.BytesIO(png_bytes))
        data = pytesseract.image_to_data(
            image, lang=language, output_type=pytesseract.Output.DICT
        )
        lines: list[OcrLine] = []
        n = len(data.get("text", []))
        for i in range(n):
            text = (data["text"][i] or "").strip()
            if not text:
                continue
            x, y = data["left"][i], data["top"][i]
            w, h = data["width"][i], data["height"][i]
            conf = data["conf"][i]
            confidence = None
            try:
                c = float(conf)
                confidence = max(0.0, min(1.0, c / 100.0)) if c >= 0 else None
            except (TypeError, ValueError):
                confidence = None
            lines.append(
                OcrLine(text=text, x0=float(x), y0=float(y), x1=float(x + w), y1=float(y + h), confidence=confidence)
            )
        return OcrResult(lines=lines, language=language, engine=self.name, engine_version=self.version)
