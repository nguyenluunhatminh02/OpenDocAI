"""Tests for the degraded scan-sample dataset (``datasets/scan_samples``).

Covers:

- ``manifest_scan.json`` structural validity against
  ``datasets/manifests/schema.json``,
- at least ten samples whose ids carry the ``scan-`` prefix and whose
  ``ground_truth_text`` is copied verbatim from ``datasets/samples/manifest.json``,
- the PNG files themselves (magic bytes, existence, ~150 dpi geometry),
- the 25 MB total-size budget,
- determinism of the degradation pipeline (fixed seed) and the three-sample
  stamp configuration,
- integration with :func:`opendoc_ai.eval.runner.load_manifest`.

Pillow is an optional dependency of this project, so the whole module skips
gracefully when it is absent.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("PIL", reason="Pillow is required for scan-sample tests")

from PIL import Image, ImageDraw  # noqa: E402  (after importorskip)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCAN_DIR = REPO_ROOT / "datasets" / "scan_samples"
MANIFEST_PATH = SCAN_DIR / "manifest_scan.json"
SCHEMA_PATH = REPO_ROOT / "datasets" / "manifests" / "schema.json"
SOURCE_MANIFEST_PATH = REPO_ROOT / "datasets" / "samples" / "manifest.json"
GEN_PATH = REPO_ROOT / "scripts" / "gen_scan_samples.py"

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_TOTAL_BYTES = 25 * 1024 * 1024
ID_PREFIX = "scan-"

# A4 rendered at 150 dpi is 1240x1755; ±4° rotation with an expanded canvas
# grows it slightly.  Bounds verify the render resolution without pinning an
# exact angle.
MIN_WIDTH, MAX_WIDTH = 1200, 1450
MIN_HEIGHT, MAX_HEIGHT = 1700, 1950


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_scan_samples", GEN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen_scan_samples = _load_generator()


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
            assert re.fullmatch(spec["pattern"], value), f"{key} fails pattern"


# ---------------------------------------------------------------------------
# Manifest validity
# ---------------------------------------------------------------------------


def test_manifest_conforms_to_schema():
    schema = _load_json(SCHEMA_PATH)
    manifest = _load_json(MANIFEST_PATH)

    assert manifest["schema_version"] == schema["properties"]["schema_version"]["const"]
    assert isinstance(manifest["name"], str) and manifest["name"]
    assert isinstance(manifest["generator"], str) and manifest["generator"]

    sample_schema = schema["$defs"]["sample"]
    assert isinstance(manifest["samples"], list)
    assert manifest["samples"], "manifest must declare at least one sample"
    for entry in manifest["samples"]:
        _validate_sample(entry, sample_schema)
        assert entry["path"].endswith(".png")
        assert (MANIFEST_PATH.parent / entry["path"]).is_file()


def test_manifest_has_at_least_ten_scan_samples():
    manifest = _load_json(MANIFEST_PATH)
    samples = manifest["samples"]

    assert len(samples) >= 10, f"expected >= 10 samples, got {len(samples)}"

    ids = [entry["id"] for entry in samples]
    assert len(ids) == len(set(ids)), "sample ids must be unique"
    for sample_id in ids:
        assert sample_id.startswith(ID_PREFIX), f"id {sample_id!r} lacks the scan- prefix"


def test_ground_truth_copied_from_source_manifest():
    manifest = _load_json(MANIFEST_PATH)
    source = {entry["id"]: entry for entry in _load_json(SOURCE_MANIFEST_PATH)["samples"]}

    for entry in manifest["samples"]:
        assert entry["id"].startswith(ID_PREFIX)
        source_id = entry["id"][len(ID_PREFIX) :]
        assert source_id in source, f"no source sample for {entry['id']!r}"
        assert entry["ground_truth_text"] == source[source_id]["ground_truth_text"]
        if "ground_truth_fields" in entry:
            assert entry["ground_truth_fields"] == source[source_id].get("ground_truth_fields")
        # Provenance of the degraded rendition.
        assert entry["source"] == "scripts/gen_scan_samples.py"
        assert entry["category"] == "scanned_pdf"


# ---------------------------------------------------------------------------
# PNG artifacts
# ---------------------------------------------------------------------------


def test_png_files_have_correct_magic_and_geometry():
    manifest = _load_json(MANIFEST_PATH)
    assert len(manifest["samples"]) >= 10

    for entry in manifest["samples"]:
        path = SCAN_DIR / entry["path"]
        assert path.is_file(), f"missing sample file: {path}"
        magic = path.read_bytes()[:8]
        assert magic == PNG_MAGIC, f"{path.name} is not a PNG (magic={magic!r})"

        with Image.open(path) as image:
            assert image.format == "PNG"
            width, height = image.size
        # 150 dpi A4, expanded by a ±4° rotation.
        assert MIN_WIDTH <= width <= MAX_WIDTH, f"{path.name} width {width}"
        assert MIN_HEIGHT <= height <= MAX_HEIGHT, f"{path.name} height {height}"


def test_total_dataset_size_under_25mb():
    files = sorted(SCAN_DIR.glob("*.png"))
    assert len(files) >= 10
    total = sum(f.stat().st_size for f in files) + MANIFEST_PATH.stat().st_size
    assert total < MAX_TOTAL_BYTES, f"dataset is {total / (1024 * 1024):.1f} MB"


# ---------------------------------------------------------------------------
# Degradation pipeline
# ---------------------------------------------------------------------------


def _tiny_page(width: int = 240, height: int = 320) -> Image.Image:
    """Deterministic stand-in for a rendered page (white with a black bar)."""

    page = Image.new("RGB", (width, height), (255, 255, 255))
    ImageDraw.Draw(page).rectangle([24, 48, width - 24, 68], fill=(0, 0, 0))
    return page


def test_degradation_pipeline_is_deterministic():
    page = _tiny_page()

    first, meta_first = gen_scan_samples.degrade_image(page, index=0)
    second, meta_second = gen_scan_samples.degrade_image(page, index=0)

    assert meta_first == meta_second
    assert first.tobytes() == second.tobytes()
    assert -4.0 <= meta_first["rotation_deg"] <= 4.0

    # A different index must draw a different noise/rotation stream.
    _, meta_other = gen_scan_samples.degrade_image(page, index=1)
    assert meta_other != meta_first


def test_stamp_overlay_applied_to_exactly_three_samples():
    gen = gen_scan_samples
    page = _tiny_page()

    stamped = [
        index
        for index in range(10)
        if gen.degrade_image(page, index=index)[1]["stamped"]
    ]

    assert stamped == list(gen.STAMP_INDICES)
    assert len(stamped) == 3

    # The committed manifest must advertise the same three stamped ids.
    manifest = _load_json(MANIFEST_PATH)
    degradation = manifest["degradation"]
    assert len(degradation["stamped_sample_ids"]) == 3
    sample_ids = {entry["id"] for entry in manifest["samples"]}
    assert set(degradation["stamped_sample_ids"]) <= sample_ids
    for angle in degradation["rotation_deg"].values():
        assert -4.0 <= angle <= 4.0
    assert degradation["render_dpi"] == 150
    assert degradation["jpeg_quality"] == 60


# ---------------------------------------------------------------------------
# Integration
# ---------------------------------------------------------------------------


def test_manifest_loads_with_eval_runner():
    from opendoc_ai.eval.runner import load_manifest

    loaded = load_manifest(MANIFEST_PATH)
    assert len(loaded) >= 10
    assert all(item.ground_truth_text for item in loaded)
    for item in loaded:
        assert item.id.startswith(ID_PREFIX)
        assert Path(item.path).is_absolute()
        assert Path(item.path).is_file()
