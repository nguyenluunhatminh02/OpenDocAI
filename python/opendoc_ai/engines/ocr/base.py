"""OCR adapter contract.

An OCR engine returns text lines with pixel boxes in the *rendered image*
frame. The pipeline is responsible for converting those to canonical page
coordinates using the recorded DPI/rotation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class OcrLine:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float | None = None


@dataclass
class OcrResult:
    lines: list[OcrLine] = field(default_factory=list)
    language: str | None = None
    engine: str = "unknown"
    engine_version: str = "unknown"


@runtime_checkable
class OcrEngine(Protocol):
    name: str
    version: str
    available: bool

    def recognize(self, png_bytes: bytes, *, language: str) -> OcrResult: ...
