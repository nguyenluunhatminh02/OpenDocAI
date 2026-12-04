"""RapidOCR adapter (ONNX runtime, CPU-only, no sudo).

RapidOCR wraps PaddleOCR / English OCR models in ONNX runtime, so it runs on
CPU without PyTorch or a system tesseract install. This is the default OCR
path for local/self-host MVP when no other engine is available.
"""

from __future__ import annotations

from opendoc_ai.engines.ocr.base import OcrLine, OcrResult


class RapidOcrEngine:
    name = "rapidocr"
    version = "1.0"

    def __init__(self) -> None:
        # Do NOT construct the ONNX engine here: RapidOCR loads several models
        # and spawns thread pools eagerly, which is slow and can exhaust threads
        # when engine discovery runs in tests or in the API process. Build it
        # lazily on first ``recognize`` call instead.
        self._engine = None
        self._available = self._try_import()

    def _try_import(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401

            return True
        except Exception:
            return False

    def _get_engine(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    @property
    def available(self) -> bool:
        return self._available

    def recognize(self, png_bytes: bytes, *, language: str = "eng") -> OcrResult:
        if not self._available:
            return OcrResult(engine=self.name, engine_version=self.version)

        try:
            engine = self._get_engine()
            # RapidOCR accepts bytes directly; result is list of [box, text, confidence]
            # where box is [[x0,y0],[x1,y1],[x2,y2],[x3,y3]] in pixel coordinates.
            result, _elapse = engine(png_bytes)
            if not result:
                return OcrResult(engine=self.name, engine_version=self.version)

            lines: list[OcrLine] = []
            for item in result:
                box, text, confidence = item[0], item[1], item[2]
                # box is 4 corners; take min/max for axis-aligned bbox
                xs = [pt[0] for pt in box]
                ys = [pt[1] for pt in box]
                x0, y0 = min(xs), min(ys)
                x1, y1 = max(xs), max(ys)
                lines.append(
                    OcrLine(
                        text=text,
                        x0=float(x0),
                        y0=float(y0),
                        x1=float(x1),
                        y1=float(y1),
                        confidence=float(confidence) if confidence is not None else None,
                    )
                )
            return OcrResult(
                lines=lines,
                language=language,
                engine=self.name,
                engine_version=self.version,
            )
        except Exception:
            return OcrResult(engine=self.name, engine_version=self.version)
