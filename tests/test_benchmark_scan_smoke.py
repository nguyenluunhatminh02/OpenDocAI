"""Smoke test for the scan benchmark runner.

Runs ``benchmarks/run_scan_benchmark.run_scan_benchmark`` over one sample
with OCR mocked (no models loaded) and asserts a structured report dict is
produced. This proves the report shape is valid; it makes no OCR-quality
claim.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).parent.parent

sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

try:
    from run_scan_benchmark import run_scan_benchmark

    HAS_RUNNER = True
except ImportError:  # pragma: no cover - runner unavailable
    HAS_RUNNER = False

pytestmark = pytest.mark.skipif(
    not HAS_RUNNER, reason="Scan benchmark runner not available"
)


def _write_png(path: Path) -> None:
    """Write a tiny valid PNG without requiring Pillow at import time."""
    try:
        from PIL import Image

        Image.new("RGB", (32, 32), (255, 255, 255)).save(path)
        return
    except Exception:  # pragma: no cover - fallback path
        pass
    # Minimal 1x1 white PNG (hand-built, no deps).
    import base64

    path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
            "2mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
    )


@pytest.fixture
def one_sample_manifest(tmp_path: Path) -> Path:
    png_path = tmp_path / "scan-smoke-001.png"
    _write_png(png_path)

    manifest = {
        "schema_version": "1.0",
        "name": "opendoc-scan-samples-smoke",
        "samples": [
            {
                "id": "scan-smoke-001",
                "source_id": "smoke-001",
                "path": png_path.name,
                "degrade_type": "noise",
                "ground_truth_text": "Hóa đơn mẫu thử nghiệm",
                "language": "vi",
            }
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return manifest_path


def _fake_ocr(path: Path) -> str:
    """Mock OCR: return the ground-truth text (CER 0) without loading models."""
    # Read sibling manifest for ground truth; fall back to a fixed string.
    manifest_path = path.parent / "manifest.json"
    if manifest_path.is_file():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for sample in data.get("samples", []):
            if sample.get("path") == path.name:
                return str(sample.get("ground_truth_text", ""))
    return "Hóa đơn mẫu thử nghiệm"


def test_scan_benchmark_report_shape(one_sample_manifest: Path, tmp_path: Path) -> None:
    """Runner on 1 sample with mocked OCR produces a valid report dict."""
    output_dir = tmp_path / "reports"
    report = run_scan_benchmark(
        one_sample_manifest,
        output_dir=output_dir,
        date_str="2026-12-05",
        engine_name="auto",
        ocr_fn=_fake_ocr,
        write_files=True,
    )

    assert isinstance(report, dict)
    assert report["type"] == "scan-benchmark"
    assert report["date"] == "2026-12-05"
    assert report["engine"] == "mock"

    # Settings block mirrors Settings(enable_ocr=True) by default.
    assert report["settings"]["enable_ocr"] is True
    assert isinstance(report["settings"]["ocr_language"], str)

    samples = report["samples"]
    assert len(samples) == 1
    sample = samples[0]
    assert sample["id"] == "scan-smoke-001"
    assert sample["degrade_type"] == "noise"
    assert sample["status"] == "ok"
    assert sample["cer"] == 0.0
    assert sample["wer"] == 0.0
    assert sample["duration_ms"] >= 0
    assert isinstance(sample["warnings"], list)
    assert sample["engine"] == "mock"

    agg = report["aggregate"]
    assert agg["total_samples"] == 1
    assert agg["successful_samples"] == 1
    assert agg["failed_samples"] == 0
    assert agg["mean_cer"] == 0.0
    assert agg["mean_wer"] == 0.0
    assert agg["success_rate"] == 1.0
    assert "by_degrade_type" in agg

    baseline = report["baseline"]
    assert "source_report" in baseline
    assert "clean_engines" in baseline
    assert "paddleocr" in baseline["clean_engines"]
    assert "easyocr" in baseline["clean_engines"]

    assert isinstance(report["warnings"], list)
    assert isinstance(report["notes"], list)

    # Dated files written.
    json_path = output_dir / "ocr-vi-scan-2026-12-05.json"
    md_path = output_dir / "ocr-vi-scan-2026-12-05.md"
    assert json_path.is_file()
    assert md_path.is_file()

    loaded: dict[str, Any] = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["type"] == "scan-benchmark"
    md_text = md_path.read_text(encoding="utf-8")
    assert "Scan Benchmark" in md_text
    assert "2026-12-05" in md_text


def test_scan_benchmark_disable_ocr(one_sample_manifest: Path, tmp_path: Path) -> None:
    """OCR disabled (Settings(enable_ocr=False)) still yields a valid shape."""
    report = run_scan_benchmark(
        one_sample_manifest,
        output_dir=tmp_path / "reports",
        date_str="2026-12-05",
        enable_ocr=False,
        write_files=False,
    )

    assert report["type"] == "scan-benchmark"
    assert report["settings"]["enable_ocr"] is False
    assert report["engine"] == "disabled"
    sample = report["samples"][0]
    assert sample["status"] == "ok"
    assert sample["engine"] == "disabled"
    # Empty hypothesis vs non-empty reference → CER 1.0, not a crash.
    assert sample["cer"] == 1.0
    assert "empty_ocr_output" in sample["warnings"]
    assert report["aggregate"]["failed_samples"] == 0
