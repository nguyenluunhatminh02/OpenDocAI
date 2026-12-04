"""Tests for the benchmark runner CLI.

Tests cover config loading, engine resolution, benchmark execution, and report
generation. Heavy engine dependencies are mocked to avoid requiring them in
the test environment.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Import the benchmark runner module
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "benchmarks"))

try:
    from runner import (
        generate_markdown_report,
        load_config,
        resolve_engine,
        run_benchmark_from_config,
    )
    HAS_RUNNER = True
except ImportError:
    HAS_RUNNER = False


@pytest.fixture
def sample_config(tmp_path: Path) -> Path:
    """Create a minimal benchmark config YAML file."""
    config_content = """
name: "Test Benchmark"
description: "Test config for unit tests"

engines:
  native-pdf:
    description: "Native PDF text extraction"
  mock-engine:
    description: "Mock engine for testing"
"""
    config_path = tmp_path / "test_config.yaml"
    config_path.write_text(config_content, encoding="utf-8")
    return config_path


@pytest.fixture
def sample_manifest(tmp_path: Path) -> Path:
    """Create a minimal manifest JSON file."""
    samples = [
        {
            "id": "sample_001",
            "path": "doc1.pdf",
            "ground_truth_text": "Xin chào thế giới",
        },
        {
            "id": "sample_002",
            "path": "doc2.pdf",
            "ground_truth_text": "Việt Nam độc lập tự do hạnh phúc",
        },
    ]
    manifest_path = tmp_path / "test_manifest.json"
    manifest_path.write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")
    return manifest_path


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_load_config_valid_yaml(sample_config: Path) -> None:
    """Test loading a valid YAML config file."""
    config = load_config(sample_config)

    assert isinstance(config, dict)
    assert config["name"] == "Test Benchmark"
    assert "engines" in config
    assert "native-pdf" in config["engines"]
    assert "mock-engine" in config["engines"]


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_load_config_missing_file(tmp_path: Path) -> None:
    """Test loading a non-existent config file raises FileNotFoundError."""
    missing_path = tmp_path / "missing.yaml"

    with pytest.raises(FileNotFoundError, match="Config file not found"):
        load_config(missing_path)


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_resolve_engine_native_pdf() -> None:
    """Test resolving the native-pdf engine returns a callable."""
    engine_fn = resolve_engine("native-pdf", {})

    assert callable(engine_fn)
    # The function should be named native_pdf_engine
    assert "native_pdf_engine" in engine_fn.__name__


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_resolve_engine_unknown() -> None:
    """Test resolving an unknown engine raises ValueError."""
    with pytest.raises(ValueError, match="Unknown engine"):
        resolve_engine("unknown-engine", {})


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_resolve_engine_tesseract_missing_deps() -> None:
    """Test that tesseract engine raises RuntimeError if deps are missing."""
    engine_fn = resolve_engine("tesseract", {"language": "vie+eng"})

    # Mock pytesseract import to fail
    with patch.dict("sys.modules", {"pytesseract": None, "PIL": None}):
        with pytest.raises(RuntimeError, match="requires pytesseract"):
            engine_fn("dummy.pdf")


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_generate_markdown_report() -> None:
    """Test Markdown report generation from benchmark results."""
    report = {
        "config": "test_config.yaml",
        "manifest": "test_manifest.json",
        "timestamp": "2026-12-04T10:00:00+00:00",
        "engines": {
            "native-pdf": {
                "samples": [
                    {"id": "sample_001", "cer": 0.05, "wer": 0.10},
                    {"id": "sample_002", "cer": 0.08, "wer": 0.15},
                ],
                "aggregate": {"mean_cer": 0.065, "mean_wer": 0.125, "count": 2},
            }
        },
    }

    md_content = generate_markdown_report(report)

    assert "# Benchmark Report" in md_content
    assert "native-pdf" in md_content
    assert "0.0650" in md_content or "0.065" in md_content
    assert "sample_001" in md_content
    assert "sample_002" in md_content


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_run_benchmark_from_config_integration(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """Integration test: run benchmark with mocked engines."""
    # Mock the engine resolution to return a simple function
    def mock_engine(path: str) -> str:
        # Return ground truth for perfect score
        return "Xin chào thế giới" if "doc1" in path else "Việt Nam độc lập tự do hạnh phúc"

    with patch("runner.resolve_engine", return_value=mock_engine):
        output_dir = tmp_path / "reports"
        report = run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=output_dir,
        )

    # Verify report structure
    assert "config" in report
    assert "manifest" in report
    assert "timestamp" in report
    assert "engines" in report

    # Verify reports were written
    assert output_dir.exists()
    json_files = list(output_dir.glob("*.json"))
    md_files = list(output_dir.glob("*.md"))

    assert len(json_files) >= 1, "JSON report not written"
    assert len(md_files) >= 1, "Markdown report not written"

    # Verify JSON report content
    json_content = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert "engines" in json_content
    assert "native-pdf" in json_content["engines"]


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_benchmark_handles_engine_errors(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """Test that benchmark handles engine errors gracefully."""
    def failing_engine(path: str) -> str:
        raise RuntimeError("Engine failed")

    with patch("runner.resolve_engine", return_value=failing_engine):
        output_dir = tmp_path / "reports"
        report = run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=output_dir,
        )

    # Per-sample engine failures are recorded on each sample, and the
    # aggregate excludes them (count == 0).
    engine_results = report["engines"]["native-pdf"]
    assert engine_results["aggregate"]["count"] == 0
    sample_errors = [s for s in engine_results["samples"] if s.get("error")]
    assert sample_errors, "expected per-sample errors to be recorded"
    assert all("RuntimeError" in s["error"] for s in sample_errors)


@pytest.mark.skipif(not HAS_RUNNER, reason="Benchmark runner not available")
def test_benchmark_empty_manifest(sample_config: Path, tmp_path: Path) -> None:
    """Test that empty manifest raises ValueError."""
    empty_manifest = tmp_path / "empty_manifest.json"
    empty_manifest.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="Manifest is empty"):
        run_benchmark_from_config(sample_config, empty_manifest)
