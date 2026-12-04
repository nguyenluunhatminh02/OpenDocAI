"""Tests for the synthetic dataset manifest and generator.

Covers:
- schema.json / example.json structural validity (without requiring jsonschema),
- the generator's ten synthetic samples and their manifest contract,
- end-to-end PDF generation with intact Vietnamese text,
- integration with :func:`opendoc_ai.eval.runner.load_manifest`.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pymupdf
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "datasets" / "manifests" / "schema.json"
EXAMPLE_PATH = REPO_ROOT / "datasets" / "manifests" / "example.json"
GEN_PATH = REPO_ROOT / "scripts" / "gen_samples.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_samples", GEN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen_samples = _load_generator()


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_sample(sample: dict, sample_schema: dict) -> None:
    """Minimal structural validation for a single manifest sample."""

    required = set(sample_schema["required"])
    assert required <= set(sample), f"missing keys: {required - set(sample)}"

    properties = sample_schema["properties"]
    for key, value in sample.items():
        assert key in properties, f"unexpected key: {key}"
        spec = properties[key]
        if "enum" in spec:
            assert value in spec["enum"], f"{key}={value!r} not in {spec['enum']}"
        expected_type = spec.get("type")
        if expected_type == "string":
            assert isinstance(value, str) and value, f"{key} must be a non-empty string"
        elif expected_type == "object":
            assert isinstance(value, dict), f"{key} must be an object"
        if "pattern" in spec:
            import re

            assert re.fullmatch(spec["pattern"], value), f"{key} fails pattern"


# ---------------------------------------------------------------------------
# Manifest files
# ---------------------------------------------------------------------------


def test_schema_json_is_valid_and_declares_required_sample_fields():
    schema = _load_json(SCHEMA_PATH)
    assert schema["$schema"].startswith("https://json-schema.org/")
    assert schema["type"] == "object"
    assert {"schema_version", "samples"} <= set(schema["required"])

    sample_schema = schema["$defs"]["sample"]
    required = set(sample_schema["required"])
    assert {
        "id",
        "path",
        "split",
        "license",
        "source",
        "document_type",
        "language",
    } <= required
    # Optional ground truth is declared but not required.
    assert "ground_truth_text" in sample_schema["properties"]
    assert "ground_truth_fields" in sample_schema["properties"]
    assert "ground_truth_text" not in required


def test_example_manifest_conforms_to_schema():
    schema = _load_json(SCHEMA_PATH)
    example = _load_json(EXAMPLE_PATH)

    assert example["schema_version"] == schema["properties"]["schema_version"]["const"]
    assert isinstance(example["samples"], list) and len(example["samples"]) == 2

    sample_schema = schema["$defs"]["sample"]
    for sample in example["samples"]:
        _validate_sample(sample, sample_schema)
        assert sample["license"] == "synthetic"
        assert "ground_truth_text" in sample


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------


def test_build_samples_returns_ten_valid_unique_samples():
    samples = gen_samples.build_samples()

    assert len(samples) == 10
    ids = [s["id"] for s in samples]
    assert len(ids) == len(set(ids)), "sample ids must be unique"
    filenames = [s["filename"] for s in samples]
    assert len(filenames) == len(set(filenames))

    allowed_types = {"invoice", "report", "receipt", "contract", "form", "other"}
    for sample in samples:
        assert sample["document_type"] in allowed_types
        assert sample["split"] in {"train", "val", "test"}
        assert sample["language"] in {"vi", "en", "vi-en"}
        assert sample["lines"]
        assert isinstance(sample["fields"], dict)


def test_generate_writes_pdfs_and_schema_shaped_manifest(tmp_path: Path):
    out_dir = tmp_path / "samples"
    manifest_path = gen_samples.generate(out_dir)
    assert manifest_path == out_dir / "manifest.json"

    pdfs = sorted(out_dir.glob("*.pdf"))
    assert len(pdfs) == 10

    manifest = _load_json(manifest_path)
    schema = _load_json(SCHEMA_PATH)
    assert manifest["schema_version"] == "1.0"
    assert len(manifest["samples"]) == 10
    sample_schema = schema["$defs"]["sample"]
    for entry in manifest["samples"]:
        _validate_sample(entry, sample_schema)
        assert entry["license"] == "synthetic"
        assert (out_dir / entry["path"]).is_file()


def test_generated_pdf_preserves_vietnamese_diacritics(tmp_path: Path):
    out_dir = tmp_path / "samples"
    gen_samples.generate(out_dir)

    invoice = out_dir / "invoice_001.pdf"
    with pymupdf.open(invoice) as doc:
        assert doc.page_count == 1
        text = doc.load_page(0).get_text()

    # Diacritics must survive the TTF embedding, not degrade to "?" or blanks.
    assert "HÓA ĐƠN BÁN HÀNG" in text
    assert "Công ty TNHH Mẫu An Phú" in text
    assert "Tổng thanh toán" in text


def test_generated_manifest_loads_with_eval_runner(tmp_path: Path):
    from opendoc_ai.eval.runner import load_manifest

    out_dir = tmp_path / "samples"
    manifest_path = gen_samples.generate(out_dir)

    loaded = load_manifest(manifest_path)
    assert len(loaded) == 10
    assert all(item.ground_truth_text for item in loaded)
    # Relative paths in the manifest resolve against the manifest directory.
    for item in loaded:
        assert Path(item.path).is_absolute()
        assert Path(item.path).is_file()
