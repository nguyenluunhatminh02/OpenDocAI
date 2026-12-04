"""EasyOCR adapter — supports Vietnamese and many other languages.

EasyOCR uses PyTorch under the hood but ships pre-trained models that download
on first use. It supports Vietnamese (``vi``) natively, which makes it the
recommended OCR path for the ``Vietnamese-first`` goal of OpenDoc AI when
PaddleOCR is not available.

Trade-offs vs RapidOCR:
- Heavier (pulls torch CPU): ~1-2 GB install, slower cold start.
- Better diacritic handling for Vietnamese/Latin scripts.
- Model downloads on first use (~100 MB per language).
"""

from __future__ import annotations

from opendoc_ai.engines.ocr.base import OcrLine, OcrResult


class EasyOcrEngine:
    name = "easyocr"
    version = "1.0"

    def __init__(self) -> None:
        self._readers: dict[tuple[str, ...], object] = {}
        self._available = self._try_import()

    def _try_import(self) -> bool:
        try:
            import easyocr  # noqa: F401
            return True
        except Exception:
            return False

    @property
    def available(self) -> bool:
        return self._available

    def _reader_for(self, langs: tuple[str, ...]):
        if langs not in self._readers:
            import easyocr
            # EasyOCR downloads models on first init; store_per_language
            # combinations so we do not reload for every call.
            self._readers[langs] = easyocr.Reader(
                list(langs),
                gpu=False,
                verbose=False,
            )
        return self._readers[langs]

    def recognize(self, png_bytes: bytes, *, language: str = "vi+en") -> OcrResult:
        if not self._available:
            return OcrResult(engine=self.name, engine_version=self.version)

        # Map our ``vie+eng`` style config to EasyOCR's language codes.
        lang_map = {
            "vie": "vi",
            "eng": "en",
            "vi": "vi",
            "en": "en",
        }
        requested = []
        for tok in language.replace("+", " ").split():
            mapped = lang_map.get(tok, tok)
            if mapped and mapped not in requested:
                requested.append(mapped)
        if not requested:
            requested = ["en"]

        try:
            reader = self._reader_for(tuple(requested))
            results = reader.readtext(png_bytes)
        except Exception:
            return OcrResult(engine=self.name, engine_version=self.version, language=language)

        lines: list[OcrLine] = []
        for box, text, confidence in results:
            if not text or not text.strip():
                continue
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            lines.append(
                OcrLine(
                    text=text.strip(),
                    x0=float(min(xs)),
                    y0=float(min(ys)),
                    x1=float(max(xs)),
                    y1=float(max(ys)),
                    confidence=float(confidence) if confidence is not None else None,
                )
            )
        return OcrResult(
            lines=lines,
            language=language,
            engine=self.name,
            engine_version=self.version,
        )
