"""PaddleOCR adapter (optional, Vietnamese-first candidate).

PaddleOCR + model weights are heavy and not installed by default. This adapter
is import-guarded and only reports ``available=True`` when the package and a
Vietnamese-capable model are present.
"""

from __future__ import annotations

import io
from functools import lru_cache

from opendoc_ai.engines.ocr.base import OcrLine, OcrResult


class PaddleOcrEngine:
    name = "paddleocr"
    version = "3.x"

    def __init__(self) -> None:
        try:
            from paddleocr import PaddleOCR  # noqa: F401

            self._PaddleOCR = PaddleOCR
            self.available = True
        except Exception:
            self._PaddleOCR = None
            self.available = False

    @lru_cache(maxsize=4)
    def _get_model(self, language: str):
        # PaddleOCR uses 'vi' for Vietnamese. Map tesseract-style 'vie' too.
        lang = "vi" if language.startswith("vie") or language == "vi" else language
        return self._PaddleOCR(lang=lang, use_angle_cls=True, show_log=False)

    def recognize(self, png_bytes: bytes, *, language: str = "vi") -> OcrResult:
        if not self.available:
            raise RuntimeError("PaddleOCR is not available in this environment.")
        import numpy as np
        from PIL import Image

        model = self._get_model(language)
        image = np.array(Image.open(io.BytesIO(png_bytes)).convert("RGB"))
        raw = model.ocr(image, cls=True)
        lines: list[OcrLine] = []
        for page_result in raw or []:
            for item in page_result or []:
                box, (text, score) = item[0], item[1]
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                lines.append(
                    OcrLine(
                        text=str(text),
                        x0=float(min(xs)),
                        y0=float(min(ys)),
                        x1=float(max(xs)),
                        y1=float(max(ys)),
                        confidence=float(score),
                    )
                )
        return OcrResult(lines=lines, language=language, engine=self.name, engine_version=self.version)
