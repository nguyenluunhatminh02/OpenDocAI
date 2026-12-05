"""Model registry for document-intelligence engines and model assets.

Persists :class:`ModelRecord` entries as JSON under
``data_dir/model_registry.json`` (full path injectable for tests).  On first
creation the registry is seeded with factual records for the engines OpenDoc
AI ships adapters for.  Licenses below refer to the component as used here;
model weights may be licensed separately from their loader code — see
``THIRD_PARTY_NOTICES.md``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from opendoc_ai.config import get_settings

__all__ = ["ModelRecord", "ModelRegistry", "SEED_RECORDS"]


@dataclass
class ModelRecord:
    """One registered model / engine asset."""

    model_id: str
    provider: str
    card_url: str | None = None
    weights_sha256: str | None = None
    license: str | None = None
    languages: list[str] = field(default_factory=list)
    runtime_deps: list[str] = field(default_factory=list)
    cpu_gpu: str | None = None
    known_limitations: str | None = None
    benchmark_results: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelRecord:
        if not isinstance(data, dict):
            raise TypeError(f"model record must be a mapping, got {type(data).__name__}")
        if "model_id" not in data:
            raise ValueError("model record is missing 'model_id'")
        known = {f.name for f in fields(cls)}
        kwargs: dict[str, Any] = {key: data[key] for key in known if key in data}
        for key in ("languages", "runtime_deps", "benchmark_results"):
            value = kwargs.get(key)
            if value is None:
                kwargs[key] = []
            elif not isinstance(value, list):
                raise ValueError(f"model record field {key!r} must be a list")
        return cls(**kwargs)


# ---------------------------------------------------------------------------
# Seed records (factual fields only; card_url left null when unknown)
# ---------------------------------------------------------------------------

SEED_RECORDS: tuple[ModelRecord, ...] = (
    ModelRecord(
        model_id="paddleocr-pp-ocrv6",
        provider="paddleocr",
        card_url=None,
        weights_sha256=None,
        license="Apache-2.0",
        languages=["vi", "en"],
        runtime_deps=["paddleocr", "paddlepaddle"],
        cpu_gpu="cpu,gpu",
        known_limitations=(
            "Optional heavy dependency; detection/recognition weights are "
            "downloaded on first use and licensed Apache-2.0 (PP-OCR model "
            "cards). Accuracy varies on low-resolution or rotated scans."
        ),
        benchmark_results=[],
    ),
    ModelRecord(
        model_id="easyocr-latin-vi",
        provider="easyocr",
        card_url=None,
        weights_sha256=None,
        license="Apache-2.0",
        languages=["vi", "en"],
        runtime_deps=["easyocr", "torch"],
        cpu_gpu="cpu,gpu",
        known_limitations=(
            "Latin/vi models require PyTorch; weights download on first use. "
            "Slower than Tesseract on CPU-only hosts."
        ),
        benchmark_results=[],
    ),
    ModelRecord(
        model_id="tesseract",
        provider="tesseract",
        card_url=None,
        weights_sha256=None,
        license="Apache-2.0",
        languages=["vie", "eng"],
        runtime_deps=["pytesseract", "tesseract-ocr"],
        cpu_gpu="cpu",
        known_limitations=(
            "Requires the system tesseract binary plus vie/eng tessdata "
            "language packs. Lower Vietnamese accuracy than PaddleOCR."
        ),
        benchmark_results=[],
    ),
    ModelRecord(
        model_id="pymupdf",
        provider="pymupdf",
        card_url=None,
        weights_sha256=None,
        license="AGPL-3.0",
        languages=[],
        runtime_deps=["pymupdf"],
        cpu_gpu="cpu",
        known_limitations=(
            "Text-layer extraction only (no OCR). AGPL-3.0 copyleft applies "
            "to distributed use; commercial licensing available from Artifex."
        ),
        benchmark_results=[],
    ),
)


class ModelRegistry:
    """JSON-backed registry of :class:`ModelRecord` entries.

    ``path`` is the full path of the JSON store.  When omitted it defaults to
    ``<settings.data_dir>/model_registry.json``.  A missing file is created and
    seeded with :data:`SEED_RECORDS`; an existing file is loaded as-is.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = get_settings().data_dir / "model_registry.json"
        self.path = Path(path)
        self._records: dict[str, ModelRecord] = {}
        self._load()

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        if not self.path.exists():
            for record in SEED_RECORDS:
                self._records[record.model_id] = record
            self._save()
            return

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            items = raw.get("models", [])
        else:
            items = raw
        if not isinstance(items, list):
            raise ValueError(
                f"{self.path}: registry JSON must be a list or an object with a 'models' list"
            )
        for item in items:
            record = ModelRecord.from_dict(item)
            self._records[record.model_id] = record

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"models": [record.to_dict() for record in self.list()]}
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    # -- API ---------------------------------------------------------------

    def register(self, record: ModelRecord) -> ModelRecord:
        """Add ``record``; reject a duplicate ``model_id``."""
        if not isinstance(record, ModelRecord):
            raise TypeError(f"record must be ModelRecord, got {type(record).__name__}")
        if record.model_id in self._records:
            raise ValueError(f"model_id already registered: {record.model_id!r}")
        self._records[record.model_id] = record
        self._save()
        return record

    def get(self, model_id: str) -> ModelRecord | None:
        """Return the record for ``model_id``, or ``None`` when absent."""
        return self._records.get(model_id)

    def list(self) -> list[ModelRecord]:
        """All records, sorted by ``model_id`` for stable output."""
        return [self._records[key] for key in sorted(self._records)]

    def remove(self, model_id: str) -> ModelRecord:
        """Delete ``model_id`` and persist; raise ``KeyError`` when absent."""
        if model_id not in self._records:
            raise KeyError(model_id)
        record = self._records.pop(model_id)
        self._save()
        return record

    def to_manifest(self) -> dict[str, Any]:
        """Export the registry as a JSON-serializable manifest mapping."""
        return {
            "version": 1,
            "models": [record.to_dict() for record in self.list()],
        }
