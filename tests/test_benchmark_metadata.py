"""Tests for Master Plan §15.6 benchmark metadata capture.

Covers ``collect_metadata()`` (platform.processor(), Python version,
torch/paddle presence, CPU count, pinned engine versions, cold-start first
sample per engine), the ``report["metadata"]`` section produced by
``run_benchmark_from_config``, and CLI backward compatibility.
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

# Import the benchmark runner module (same pattern as test_benchmark_runner)
sys.path.insert(0, str(Path(__file__).parent.parent / "benchmarks"))

try:
    import runner

    HAS_RUNNER = True
except (ImportError, SystemExit):
    HAS_RUNNER = False

pytestmark = pytest.mark.skipif(
    not HAS_RUNNER, reason="Benchmark runner not available"
)


@pytest.fixture
def sample_config(tmp_path: Path) -> Path:
    """Create a minimal benchmark config YAML file."""
    config_content = """
name: "Metadata Benchmark"
description: "Config for §15.6 metadata tests"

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


def _module_present(module_name: str) -> bool:
    """Reference implementation mirroring runner._module_present."""
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError, AttributeError, ModuleNotFoundError):
        return False


def _fake_engine_status(engine_name: str) -> dict[str, Any]:
    """Deterministic engine_status stub: every engine available, pinned version."""
    return {
        "available": True,
        "version": "9.9.9-test",
        "requires": [],
        "error": None,
    }


def _mock_engine(path: str) -> str:
    """Engine stub returning ground truth for perfect scores."""
    if "doc1" in path:
        return "Xin chào thế giới"
    return "Việt Nam độc립 tự do hạnh phúc"


# ---------------------------------------------------------------------------
# collect_metadata()
# ---------------------------------------------------------------------------


def test_collect_metadata_captures_environment() -> None:
    """collect_metadata() records processor, Python version, CPU count."""
    meta = runner.collect_metadata()

    assert meta["processor"]  # non-empty (processor or machine fallback)
    assert meta["python_version"] == platform.python_version()
    assert meta["cpu_count"] == os.cpu_count()
    assert isinstance(meta["torch_present"], bool)
    assert isinstance(meta["paddle_present"], bool)
    assert meta["engine_versions"] == {}
    assert meta["cold_start_first_sample"] == {}


def test_torch_paddle_presence_matches_environment() -> None:
    """torch_present / paddle_present reflect actual importability."""
    meta = runner.collect_metadata()

    assert meta["torch_present"] == _module_present("torch")
    assert meta["paddle_present"] == (
        _module_present("paddle") or _module_present("paddleocr")
    )


def test_collect_metadata_passes_pinned_versions_and_cold_start() -> None:
    """Engine versions and cold-start first samples pass through unchanged."""
    meta = runner.collect_metadata(
        {"native-pdf": "1.2.3"},
        {"native-pdf": "sample_001"},
    )

    assert meta["engine_versions"] == {"native-pdf": "1.2.3"}
    assert meta["cold_start_first_sample"] == {"native-pdf": "sample_001"}


def test_pin_engine_version_prefers_status() -> None:
    """_pin_engine_version prefers the status version over metadata lookup."""
    status = {"version": "9.9.9-test"}
    assert runner._pin_engine_version("native-pdf", status) == "9.9.9-test"

    # Falls back to importlib.metadata when status version is None.
    fallback = runner._pin_engine_version("native-pdf", {"version": None})
    assert fallback is None or isinstance(fallback, str)

    # Unknown engine names without a status version map to None.
    assert runner._pin_engine_version("mock-engine", {"version": None}) is None


# ---------------------------------------------------------------------------
# report["metadata"] from run_benchmark_from_config
# ---------------------------------------------------------------------------


def test_report_includes_metadata_section(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """The benchmark report carries a §15.6 'metadata' section."""
    with (
        patch("runner.resolve_engine", return_value=_mock_engine),
        patch("runner.engine_status", side_effect=_fake_engine_status),
    ):
        report = runner.run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=tmp_path / "reports",
        )

    assert "metadata" in report
    meta = report["metadata"]
    assert meta["processor"]
    assert meta["python_version"] == platform.python_version()
    assert meta["cpu_count"] == os.cpu_count()
    assert isinstance(meta["torch_present"], bool)
    assert isinstance(meta["paddle_present"], bool)
    # Pinned engine versions come from the (stubbed) engine_status.
    assert meta["engine_versions"]["native-pdf"] == "9.9.9-test"
    assert meta["engine_versions"]["mock-engine"] == "9.9.9-test"
    # Cold-start sample is the first sample for each engine.
    assert meta["cold_start_first_sample"]["native-pdf"] == "sample_001"
    assert meta["cold_start_first_sample"]["mock-engine"] == "sample_001"


def test_first_sample_flagged_cold_start(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """The first sample per engine carries cold_start=True; the rest False."""
    with (
        patch("runner.resolve_engine", return_value=_mock_engine),
        patch("runner.engine_status", side_effect=_fake_engine_status),
    ):
        report = runner.run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=tmp_path / "reports",
        )

    samples = report["engines"]["native-pdf"]["samples"]
    assert len(samples) == 2
    assert samples[0]["cold_start"] is True
    assert samples[1]["cold_start"] is False


def test_report_metadata_written_to_json_file(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """The on-disk JSON report includes the metadata section."""
    output_dir = tmp_path / "reports"
    with (
        patch("runner.resolve_engine", return_value=_mock_engine),
        patch("runner.engine_status", side_effect=_fake_engine_status),
    ):
        runner.run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=output_dir,
        )

    json_files = list(output_dir.glob("*.json"))
    assert json_files, "JSON report not written"
    json_content = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert "metadata" in json_content
    assert json_content["metadata"]["python_version"] == platform.python_version()


def test_markdown_report_includes_metadata_section(
    sample_config: Path,
    sample_manifest: Path,
    tmp_path: Path,
) -> None:
    """The Markdown report renders the metadata section when present."""
    with (
        patch("runner.resolve_engine", return_value=_mock_engine),
        patch("runner.engine_status", side_effect=_fake_engine_status),
    ):
        report = runner.run_benchmark_from_config(
            sample_config,
            sample_manifest,
            output_dir=tmp_path / "reports",
        )

    md_content = runner.generate_markdown_report(report)
    assert "## Metadata" in md_content
    assert "Processor:" in md_content
    assert "torch present:" in md_content
    assert "9.9.9-test" in md_content


def test_markdown_report_without_metadata_is_backward_compatible() -> None:
    """generate_markdown_report still works when metadata is absent."""
    report = {
        "config": "test_config.yaml",
        "manifest": "test_manifest.json",
        "timestamp": "2026-12-04T10:00:00+00:00",
        "engines": {},
    }
    md_content = runner.generate_markdown_report(report)

    assert "# Benchmark Report" in md_content
    assert "## Metadata" not in md_content


# ---------------------------------------------------------------------------
# CLI backward compatibility
# ---------------------------------------------------------------------------


def test_cli_backward_compatible_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI accepts the original flags and forwards them unchanged."""
    captured: dict[str, Any] = {}

    def fake_run(config: Any, manifest: Any, output_dir: Any = None, warm_runs: int = 1) -> dict[str, Any]:
        captured["config"] = config
        captured["manifest"] = manifest
        captured["output_dir"] = output_dir
        captured["warm_runs"] = warm_runs
        return {}

    monkeypatch.setattr(runner, "run_benchmark_from_config", fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runner.py",
            "--config",
            "cfg.yaml",
            "--manifest",
            "m.json",
            "--output-dir",
            "out",
            "--warm-runs",
            "3",
        ],
    )
    assert runner.main() == 0
    assert captured["config"] == Path("cfg.yaml")
    assert captured["manifest"] == Path("m.json")
    assert captured["output_dir"] == Path("out")
    assert captured["warm_runs"] == 3

    # Default warm_runs remains 1 when the flag is omitted.
    monkeypatch.setattr(
        sys,
        "argv",
        ["runner.py", "--config", "cfg.yaml", "--manifest", "m.json"],
    )
    assert runner.main() == 0
    assert captured["warm_runs"] == 1


def test_cli_smoke_flag_backward_compatible(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI still supports --smoke without --config."""
    captured: dict[str, Any] = {}

    def fake_smoke(manifest: Any, output_dir: Any = None, date_str: str = "2026-12-04") -> dict[str, Any]:
        captured["manifest"] = manifest
        captured["output_dir"] = output_dir
        captured["date_str"] = date_str
        return {}

    monkeypatch.setattr(runner, "run_smoke_benchmark", fake_smoke)
    monkeypatch.setattr(
        sys,
        "argv",
        ["runner.py", "--manifest", "m.json", "--smoke", "--date", "2026-12-05"],
    )
    assert runner.main() == 0
    assert captured["manifest"] == Path("m.json")
    assert captured["date_str"] == "2026-12-05"
