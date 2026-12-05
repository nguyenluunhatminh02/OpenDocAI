"""Smoke tests for the downloaded reference receipt subsets (CORD, SROIE).

These tests validate that the small reference subsets under
``datasets/reference/{cord,sroie}/`` are well-formed: each image has a
matching JSON sidecar, the JSON parses, and the expected top-level keys are
present. They do NOT assert any OCR quality.

Every test skips cleanly when the reference data is absent or empty, so the
suite stays green in environments where the datasets were not (or could not
be) downloaded. See ``datasets/reference/README.md`` and
``THIRD_PARTY_DATASETS.md`` for provenance and license notes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REFERENCE_ROOT = REPO_ROOT / "datasets" / "reference"
CORD_DIR = REFERENCE_ROOT / "cord"
SROIE_DIR = REFERENCE_ROOT / "sroie"


def _image_files(directory: Path, extensions: tuple[str, ...] = (".jpg", ".jpeg", ".png")) -> list[Path]:
    """Return sorted image files in ``directory`` (non-recursive)."""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.suffix.lower() in extensions)


def _skip_if_empty(directory: Path, name: str) -> None:
    """Skip the calling test when ``directory`` is missing or has no images."""
    if not directory.is_dir():
        pytest.skip(f"{name} reference directory not present: {directory}")
    if not _image_files(directory):
        pytest.skip(f"{name} reference directory is empty: {directory}")


# ---------------------------------------------------------------------------
# CORD
# ---------------------------------------------------------------------------

class TestCordReference:
    """Tests for the CORD receipt-parsing reference subset."""

    def test_cord_has_images(self) -> None:
        _skip_if_empty(CORD_DIR, "CORD")
        images = _image_files(CORD_DIR)
        assert images, "CORD directory has no images"
        assert len(images) >= 1

    def test_cord_each_image_has_json_sidecar(self) -> None:
        _skip_if_empty(CORD_DIR, "CORD")
        missing: list[str] = []
        for img in _image_files(CORD_DIR):
            sidecar = img.with_suffix(".json")
            if not sidecar.is_file():
                missing.append(img.name)
        assert not missing, f"CORD images without JSON sidecar: {missing}"

    def test_cord_json_parses_and_has_gt_parse(self) -> None:
        _skip_if_empty(CORD_DIR, "CORD")
        checked = 0
        for js in sorted(CORD_DIR.glob("*.json")):
            data = json.loads(js.read_text(encoding="utf-8"))
            assert isinstance(data, dict), f"{js.name}: top-level must be object"
            # The CORD mirror stores the parsed receipt under `gt_parse`.
            assert "gt_parse" in data, f"{js.name}: missing 'gt_parse' key"
            gt = data["gt_parse"]
            assert isinstance(gt, dict), f"{js.name}: gt_parse must be object"
            # At least one of the canonical CORD sections should be present.
            assert any(k in gt for k in ("menu", "total", "vat", "sub_total")), (
                f"{js.name}: gt_parse has none of menu/total/vat/sub_total"
            )
            checked += 1
        assert checked >= 1, "no CORD JSON files to validate"


# ---------------------------------------------------------------------------
# SROIE
# ---------------------------------------------------------------------------

class TestSroieReference:
    """Tests for the SROIE receipt-OCR reference subset."""

    def test_sroie_has_images(self) -> None:
        _skip_if_empty(SROIE_DIR, "SROIE")
        images = _image_files(SROIE_DIR)
        assert images, "SROIE directory has no images"
        assert len(images) >= 1

    def test_sroie_each_image_has_json_sidecar(self) -> None:
        _skip_if_empty(SROIE_DIR, "SROIE")
        missing: list[str] = []
        for img in _image_files(SROIE_DIR):
            sidecar = img.with_suffix(".json")
            if not sidecar.is_file():
                missing.append(img.name)
        assert not missing, f"SROIE images without JSON sidecar: {missing}"

    def test_sroie_json_parses_and_has_ocr_array(self) -> None:
        _skip_if_empty(SROIE_DIR, "SROIE")
        checked = 0
        for js in sorted(SROIE_DIR.glob("*.json")):
            data = json.loads(js.read_text(encoding="utf-8"))
            assert isinstance(data, dict), f"{js.name}: top-level must be object"
            assert "ocr" in data, f"{js.name}: missing 'ocr' key"
            ocr = data["ocr"]
            assert isinstance(ocr, list), f"{js.name}: 'ocr' must be a list"
            assert len(ocr) >= 1, f"{js.name}: 'ocr' list is empty"
            for i, entry in enumerate(ocr):
                assert isinstance(entry, dict), f"{js.name}[{i}]: entry must be object"
                assert "box" in entry and "text" in entry, (
                    f"{js.name}[{i}]: entry missing box/text"
                )
                # box is a 4-point polygon: list of 4 [x, y] pairs.
                box = entry["box"]
                assert isinstance(box, list) and len(box) == 4, (
                    f"{js.name}[{i}]: box must have 4 points"
                )
            checked += 1
        assert checked >= 1, "no SROIE JSON files to validate"


# ---------------------------------------------------------------------------
# Cross-dataset
# ---------------------------------------------------------------------------

class TestReferenceTree:
    """Tests for the reference-datasets tree as a whole."""

    def test_reference_readme_exists(self) -> None:
        readme = REFERENCE_ROOT / "README.md"
        if not REFERENCE_ROOT.is_dir():
            pytest.skip("datasets/reference/ not present")
        assert readme.is_file(), (
            "datasets/reference/README.md must document available/unavailable subsets"
        )

    def test_third_party_datasets_doc_mentions_reference_subsets(self) -> None:
        doc = REPO_ROOT / "THIRD_PARTY_DATASETS.md"
        if not doc.is_file():
            pytest.skip("THIRD_PARTY_DATASETS.md not present")
        text = doc.read_text(encoding="utf-8")
        assert "datasets/reference/cord" in text, (
            "THIRD_PARTY_DATASETS.md must mention datasets/reference/cord"
        )
        assert "datasets/reference/sroie" in text, (
            "THIRD_PARTY_DATASETS.md must mention datasets/reference/sroie"
        )
