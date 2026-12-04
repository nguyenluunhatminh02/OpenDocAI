"""Smoke test for the benchmark runner.

Runs the runner over two real sample PDFs with the built-in native-pdf engine
and asserts a structured report is produced. This proves the benchmark
infrastructure actually works end-to-end; it makes no OCR-quality claim.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SAMPLES_DIR = REPO_ROOT / "datasets" / "samples"

sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

try:
    from runner import run_smoke_benchmark
    HAS_RUNNER = True
except ImportError:
    HAS_RUNNER = False

pytestmark = pytest.mark.skipif(
    not HAS_RUNNER, reason="Benchmark runner not available"
)


@pytest.fixture
def two_sample_manifest(tmp_path: Path) -> Path:
    samples = [
        {
            "id": "smoke-invoice-001",
            "path": str(SAMPLES_DIR / "invoice_001.pdf"),
            "ground_truth_text": "",
        },
        {
            "id": "smoke-report-001",
            "path": str(SAMPLES_DIR / "report_001.pdf"),
            "ground_truth_text": "",
        },
    ]
    manifest_path = tmp_path / "smoke_manifest.json"
    manifest_path.write_text(json.dumps(samples), encoding="utf-8")
    return manifest_path


@pytest.mark.skipif(
    not (SAMPLES_DIR / "invoice_001.pdf").is_file(),
    reason="sample PDFs not generated",
)
def test_smoke_benchmark_produces_report(
    two_sample_manifest: Path, tmp_path: Path
) -> None:
    output_dir = tmp_path / "reports"
    report = run_smoke_benchmark(
        two_sample_manifest, output_dir=output_dir, date_str="2026-12-04"
    )

    assert isinstance(report, dict)
    assert report["type"] == "smoke-benchmark"
    assert report["date"] == "2026-12-04"
    assert report["engine"] == "native-pdf"

    samples = report["samples"]
    assert len(samples) == 2
    assert all(s["status"] == "ok" for s in samples)
    assert all(s["elements"] > 0 for s in samples)
    assert all(s["duration_ms"] >= 0 for s in samples)

    agg = report["aggregate"]
    assert agg["total_samples"] == 2
    assert agg["successful_samples"] == 2
    assert agg["failed_samples"] == 0
    assert agg["total_elements"] > 0


@pytest.mark.skipif(
    not (SAMPLES_DIR / "invoice_001.pdf").is_file(),
    reason="sample PDFs not generated",
)
def test_smoke_benchmark_writes_dated_files(
    two_sample_manifest: Path, tmp_path: Path
) -> None:
    output_dir = tmp_path / "reports"
    run_smoke_benchmark(
        two_sample_manifest, output_dir=output_dir, date_str="2026-12-04"
    )

    json_path = output_dir / "smoke-2026-12-04.json"
    md_path = output_dir / "smoke-2026-12-04.md"

    assert json_path.is_file()
    assert md_path.is_file()

    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["type"] == "smoke-benchmark"
    assert "smoke benchmark" in md_path.read_text(encoding="utf-8").lower()
