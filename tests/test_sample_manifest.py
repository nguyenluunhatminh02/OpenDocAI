"""Tests for the synthetic dataset manifest and generator.

Covers:
- schema.json / example.json structural validity (without requiring jsonschema),
- the original ten synthetic samples from scripts/gen_samples.py,
- the twelve varied synthetic samples from datasets/make_samples.py,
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
VARIED_GEN_PATH = REPO_ROOT / "datasets" / "make_samples.py"
GUIDELINES_PATH = REPO_ROOT / "datasets" / "annotation-guidelines" / "README.md"


def _load_generator(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen_samples = _load_generator(GEN_PATH, "gen_samples")
varied_gen = _load_generator(VARIED_GEN_PATH, "make_samples")

EXPECTED_CATEGORIES = {
    "digital_pdf",
    "scanned_pdf",
    "low_resolution",
    "rotated_skewed",
    "multi_column",
    "dense_table",
    "borderless_table",
    "form_key_value",
    "vietnamese_diacritics",
    "vi_en_mixed",
    "with_charts",
    "with_headers_footers",
}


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
    # category enum covers all benchmark layout groups from annotation guidelines
    assert "category" in sample_schema["properties"]
    assert set(sample_schema["properties"]["category"]["enum"]) == EXPECTED_CATEGORIES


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
# Annotation guidelines
# ---------------------------------------------------------------------------


def test_annotation_guidelines_exist_and_cover_required_topics():
    assert GUIDELINES_PATH.is_file(), "datasets/annotation-guidelines/README.md must exist"
    text = GUIDELINES_PATH.read_text(encoding="utf-8")

    required_topics = [
        "Class Definitions",
        "Coordinate Convention",
        "normalized_0_1",
        "top_left",
        "Uncertain Label Policy",
        "Double-Annotation Protocol",
        "Examples",
    ]
    for topic in required_topics:
        assert topic in text, f"annotation guidelines missing topic: {topic}"

    # Every ElementType enum value must be defined in the class table.
    schema_doc = REPO_ROOT / "python" / "opendoc_ai" / "schemas" / "document.py"
    import re

    enum_block = schema_doc.read_text(encoding="utf-8")
    enum_match = re.search(r"class ElementType\(str, Enum\):(.*?)\n\n", enum_block, re.DOTALL)
    assert enum_match is not None
    for name in re.findall(r"^\s+(\w+) = ", enum_match.group(1), re.MULTILINE):
        assert f"`{name}`" in text, f"guidelines missing ElementType `{name}`"


# ---------------------------------------------------------------------------
# Generator (original ten samples)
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


# ---------------------------------------------------------------------------
# Varied generator (twelve samples)
# ---------------------------------------------------------------------------


def test_varied_build_samples_returns_twelve_valid_unique_samples():
    samples = varied_gen.build_samples()

    assert 10 <= len(samples) <= 15
    ids = [s["id"] for s in samples]
    assert len(ids) == len(set(ids)), "sample ids must be unique"
    filenames = [s["filename"] for s in samples]
    assert len(filenames) == len(set(filenames))

    allowed_types = {"invoice", "report", "receipt", "contract", "form", "other"}
    allowed_langs = {"vi", "en", "vi-en"}
    categories_seen: set[str] = set()

    for sample in samples:
        assert sample["document_type"] in allowed_types
        assert sample["split"] in {"train", "val", "test"}
        assert sample["language"] in allowed_langs
        assert sample["category"] in EXPECTED_CATEGORIES
        categories_seen.add(sample["category"])
        assert sample["reading"], "ground truth reading order must be non-empty"
        assert isinstance(sample["fields"], dict)

    # Must cover the layout groups requested for this dataset slice.
    for required in ("multi_column", "borderless_table", "with_headers_footers", "vi_en_mixed", "rotated_skewed"):
        assert required in categories_seen, f"missing category: {required}"

    # Skewed samples carry a small non-zero angle.
    skewed = [s for s in samples if s["category"] == "rotated_skewed"]
    assert skewed
    for sample in skewed:
        assert 0.5 <= abs(sample["skew_deg"]) <= 3.0


def test_varied_generate_writes_pdfs_and_enriched_manifest(tmp_path: Path):
    out_dir = tmp_path / "varied"
    manifest_path = varied_gen.generate(out_dir)
    assert manifest_path == out_dir / "manifest.json"

    pdfs = sorted(out_dir.glob("*.pdf"))
    assert 10 <= len(pdfs) <= 15

    manifest = _load_json(manifest_path)
    schema = _load_json(SCHEMA_PATH)
    assert manifest["schema_version"] == "1.0"
    assert len(manifest["samples"]) == len(pdfs)
    sample_schema = schema["$defs"]["sample"]

    for entry in manifest["samples"]:
        _validate_sample(entry, sample_schema)
        # Manifest must carry the fields required by this dataset slice.
        for key in ("source", "license", "ground_truth_text", "category", "language"):
            assert key in entry and entry[key], f"manifest entry missing {key}"
        assert entry["license"] == "synthetic"
        assert entry["source"] == "datasets/make_samples.py"
        assert entry["category"] in EXPECTED_CATEGORIES
        assert (out_dir / entry["path"]).is_file()


def test_varied_pdf_preserves_vietnamese_diacritics(tmp_path: Path):
    out_dir = tmp_path / "varied"
    varied_gen.generate(out_dir)

    with pymupdf.open(out_dir / "invoice_008.pdf") as doc:
        assert doc.page_count == 1
        text = doc.load_page(0).get_text()

    assert "HÓA ĐƠN BÁN HÀNG" in text
    assert "Công ty TNHH Mẫu An Phú" in text
    assert "Tổng thanh toán: 4.573.800 VND" in text


def test_varied_multi_column_and_bilingual_content(tmp_path: Path):
    out_dir = tmp_path / "varied"
    varied_gen.generate(out_dir)

    with pymupdf.open(out_dir / "multicol_001.pdf") as doc:
        multicol_text = doc.load_page(0).get_text()
    assert "BÁO CÁO THỊ TRƯỜNG NGÀNH CÔNG NGHỆ" in multicol_text
    # Column-major reading order must appear in ground truth.
    manifest = _load_json(out_dir / "manifest.json")
    by_id = {e["id"]: e for e in manifest["samples"]}
    gt = by_id["varied-multicol-001"]["ground_truth_text"]
    assert gt.index("Nền kinh tế số") < gt.index("Hạ tầng băng thông rộng")

    with pymupdf.open(out_dir / "contract_004.pdf") as doc:
        contract_text = doc.load_page(0).get_text()
    assert "HỢP ĐỒNG THUÊ DỊCH VỤ" in contract_text
    assert "SERVICE AGREEMENT" in contract_text
    assert "Bên A cung cấp" in contract_text
    assert "Party A shall deliver" in contract_text


def test_varied_skewed_pdf_keeps_readable_text(tmp_path: Path):
    out_dir = tmp_path / "varied"
    varied_gen.generate(out_dir)

    with pymupdf.open(out_dir / "skew_011.pdf") as doc:
        assert doc.page_count == 1
        text = doc.load_page(0).get_text()
    assert "PHIẾU GHI NHẬN YÊU CẦU HỖ TRỢ" in text
    assert "YC-2026-1024" in text


def test_varied_manifest_loads_with_eval_runner(tmp_path: Path):
    from opendoc_ai.eval.runner import load_manifest

    out_dir = tmp_path / "varied"
    manifest_path = varied_gen.generate(out_dir)

    loaded = load_manifest(manifest_path)
    assert len(loaded) == 12
    assert all(item.ground_truth_text for item in loaded)
    for item in loaded:
        assert Path(item.path).is_absolute()
        assert Path(item.path).is_file()
