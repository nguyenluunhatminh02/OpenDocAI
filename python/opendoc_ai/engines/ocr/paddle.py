"""PaddleOCR adapter (optional, Vietnamese-first candidate).

Supports both PaddleOCR 2.x (``ocr(image, cls=True)``) and 3.x
(``predict(image)`` / ``ocr(image)`` with the new result objects). Heavy deps
and model weights are not installed by default; the adapter is import-guarded
and only reports ``available=True`` when PaddleOCR imports successfully.

Models download on first use and are cached by PaddleOCR under
``~/.paddlex/official_models`` (3.x) or ``~/.paddleocr`` (2.x).
"""

from __future__ import annotations

import io
from functools import lru_cache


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

    @staticmethod
    def _map_lang(language: str) -> str:
        # PaddleOCR uses 'vi' for Vietnamese; accept tesseract-style 'vie'.
        if language.startswith("vie") or language == "vi":
            return "vi"
        if language.startswith("eng") or language == "en":
            return "en"
        return language.split("+")[0]

    @lru_cache(maxsize=4)
    def _get_model(self, lang: str):
        # PaddleOCR 3.x rejects ``show_log``/``use_angle_cls`` (deprecated or
        # removed). ``enable_mkldnn=False`` avoids a oneDNN PIR conversion crash
        # seen with some paddlepaddle/paddlex combinations on CPU. Try modern
        # kwargs first, then fall back to 2.x kwargs.
        try:
            return self._PaddleOCR(
                lang=lang,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                enable_mkldnn=False,
            )
        except TypeError:
            try:
                return self._PaddleOCR(lang=lang, use_textline_orientation=True, enable_mkldnn=False)
            except TypeError:
                return self._PaddleOCR(lang=lang, use_angle_cls=True, show_log=False)

    def _iter_lines_v3(self, raw) -> list[tuple[str, float, list]]:
        """Normalise PaddleOCR 3.x predict() results into (text, score, box)."""
        out: list[tuple[str, float, list]] = []
        for res in raw or []:
            # v3 result objects expose a dict-like ``.json`` / mapping.
            payload = None
            if isinstance(res, dict):
                payload = res
            elif hasattr(res, "json"):
                try:
                    payload = res.json
                except Exception:
                    payload = None
            if not payload:
                continue
            # The dict usually has {"res": {"rec_texts": [...], "rec_scores": [...],
            # "rec_polys": [[[x,y],...], ...]}}
            inner = payload.get("res", payload) if isinstance(payload, dict) else payload
            texts = inner.get("rec_texts") or inner.get("texts") or []
            scores = inner.get("rec_scores") or inner.get("scores") or []
            polys = inner.get("rec_polys") or inner.get("dt_polys") or inner.get("boxes") or []
            for i, text in enumerate(texts):
                score = float(scores[i]) if i < len(scores) else 0.0
                box = polys[i] if i < len(polys) else []
                out.append((str(text), score, box))
        return out

    def _iter_lines_v2(self, raw) -> list[tuple[str, float, list]]:
        out: list[tuple[str, float, list]] = []
        for page_result in raw or []:
            for item in page_result or []:
                box, (text, score) = item[0], item[1]
                out.append((str(text), float(score), box))
        return out

    def recognize(self, png_bytes: bytes, *, language: str = "vi"):
        from opendoc_ai.engines.ocr.base import OcrLine, OcrResult

        if not self.available:
            raise RuntimeError("PaddleOCR is not available in this environment.")
        import numpy as np
        from PIL import Image

        lang = self._map_lang(language)
        model = self._get_model(lang)
        image = np.array(Image.open(io.BytesIO(png_bytes)).convert("RGB"))

        # Try 3.x predict() first, then 2.x ocr().
        triples: list[tuple[str, float, list]]
        try:
            raw = model.predict(image)
            triples = self._iter_lines_v3(raw)
            if not triples:
                raise AttributeError("empty v3 result")
        except Exception:
            try:
                raw = model.ocr(image, cls=True)
            except TypeError:
                raw = model.ocr(image)
            triples = self._iter_lines_v2(raw)

        lines: list[OcrLine] = []
        for text, score, box in triples:
            if not text or not text.strip():
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            if not xs or not ys:
                continue
            lines.append(
                OcrLine(
                    text=text.strip(),
                    x0=float(min(xs)),
                    y0=float(min(ys)),
                    x1=float(max(xs)),
                    y1=float(max(ys)),
                    confidence=score if score is not None else None,
                )
            )
        return OcrResult(lines=lines, language=language, engine=self.name, engine_version=self.version)
