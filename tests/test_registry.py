"""Tests for the evaluation model registry (opendoc_ai.eval.registry)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendoc_ai.eval.registry import SEED_RECORDS, ModelRecord, ModelRegistry


def _record(model_id: str = "demo-model") -> ModelRecord:
    return ModelRecord(
        model_id=model_id,
        provider="test-provider",
        card_url=None,
        weights_sha256=None,
        license="Apache-2.0",
        languages=["vi"],
        runtime_deps=["demo"],
        cpu_gpu="cpu",
        known_limitations="synthetic test record",
        benchmark_results=[],
    )


def _registry(tmp_path: Path) -> ModelRegistry:
    return ModelRegistry(tmp_path / "model_registry.json")


def test_register_and_get(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    record = _record()
    registry.register(record)

    fetched = registry.get("demo-model")
    assert fetched is not None
    assert fetched == record
    assert registry.get("does-not-exist") is None
    assert "demo-model" in {r.model_id for r in registry.list()}


def test_roundtrip_persists_to_json(tmp_path: Path) -> None:
    path = tmp_path / "model_registry.json"
    registry = ModelRegistry(path)
    registry.register(_record("roundtrip-model"))

    assert path.is_file()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    assert isinstance(payload["models"], list)
    by_id = {m["model_id"]: m for m in payload["models"]}
    assert "roundtrip-model" in by_id
    assert by_id["roundtrip-model"]["provider"] == "test-provider"

    # A fresh instance over the same path sees the persisted record.
    reloaded = ModelRegistry(path)
    fetched = reloaded.get("roundtrip-model")
    assert fetched is not None
    assert fetched.model_id == "roundtrip-model"
    assert fetched.provider == "test-provider"
    assert fetched.languages == ["vi"]


def test_duplicate_id_rejected(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.register(_record("dup"))

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_record("dup"))

    # The failed registration must not clobber the original.
    kept = registry.get("dup")
    assert kept is not None
    assert kept.provider == "test-provider"


def test_seed_records_present(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    ids = {r.model_id for r in registry.list()}
    expected = {"paddleocr-pp-ocrv6", "easyocr-latin-vi", "tesseract", "pymupdf"}
    assert expected <= ids
    assert len(SEED_RECORDS) == 4

    paddle = registry.get("paddleocr-pp-ocrv6")
    assert paddle is not None
    assert paddle.license == "Apache-2.0"
    assert paddle.card_url is None
    assert paddle.weights_sha256 is None
    assert "vi" in paddle.languages

    easy = registry.get("easyocr-latin-vi")
    assert easy is not None
    assert easy.license == "Apache-2.0"

    tess = registry.get("tesseract")
    assert tess is not None
    assert tess.license == "Apache-2.0"

    pymupdf = registry.get("pymupdf")
    assert pymupdf is not None
    assert pymupdf.license == "AGPL-3.0"

    # Seeds are written to disk on first creation.
    on_disk = json.loads((tmp_path / "model_registry.json").read_text(encoding="utf-8"))
    assert expected <= {m["model_id"] for m in on_disk["models"]}


def test_remove_and_to_manifest(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.register(_record("temp-model"))

    manifest = registry.to_manifest()
    assert manifest["version"] == 1
    assert {m["model_id"] for m in manifest["models"]} >= {
        "temp-model",
        "paddleocr-pp-ocrv6",
    }
    # Manifest is JSON-serializable.
    json.dumps(manifest)

    removed = registry.remove("temp-model")
    assert removed.model_id == "temp-model"
    assert registry.get("temp-model") is None

    with pytest.raises(KeyError):
        registry.remove("temp-model")
