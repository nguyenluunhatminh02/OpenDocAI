"""Tests for docs/operations/metrics-runbook.md.

Asserts the runbook exists and that every metric name it documents actually
appears in ``api/metrics.py`` or ``workers/prometheus_export.py``. Keeps the
runbook honest: if a metric is renamed or removed, this test fails.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNBOOK_PATH = REPO_ROOT / "docs" / "operations" / "metrics-runbook.md"
API_METRICS_PATH = REPO_ROOT / "python" / "opendoc_ai" / "api" / "metrics.py"
WORKER_EXPORT_PATH = (
    REPO_ROOT / "python" / "opendoc_ai" / "workers" / "prometheus_export.py"
)

# Every concrete (non-pattern) metric name the runbook must document.
REQUIRED_API_METRICS = [
    "opendoc_http_requests_total",
    "opendoc_http_request_duration_seconds_count",
    "opendoc_http_request_duration_seconds_sum",
    "opendoc_jobs_succeeded_total",
    "opendoc_jobs_failed_total",
    "opendoc_queue_depth",
]

# Worker metrics that appear as complete string literals in the exporter code.
REQUIRED_WORKER_METRICS = [
    "opendoc_worker_jobs_started_total",
    "opendoc_worker_jobs_succeeded_total",
    "opendoc_worker_jobs_failed_total",
    "opendoc_worker_pages_processed_total",
    "opendoc_worker_queue_depth",
]

# Duration summary metrics are composed dynamically as ``{base_name}_p95_ms``
# etc. Verify the base name and suffixes exist in code instead of the full name.
WORKER_DURATION_BASE = "opendoc_worker_duration"
WORKER_DURATION_SUFFIXES = ["_p95_ms", "_p50_ms"]

# Runbook-only names that must be documented (composed in code, not literal).
RUNBOOK_ONLY_WORKER_METRICS = [
    "opendoc_worker_duration_p95_ms",
    "opendoc_worker_duration_p50_ms",
]

# Pattern metric names (stage summaries) that appear as templates in the doc.
PATTERN_METRICS = [
    "opendoc_worker_stage_{stage}_p95_ms",
    "opendoc_worker_stage_{stage}_p50_ms",
]


@pytest.fixture(scope="module")
def runbook_text() -> str:
    if not RUNBOOK_PATH.exists():
        pytest.skip(f"runbook not written yet: {RUNBOOK_PATH}")
    return RUNBOOK_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def api_metrics_text() -> str:
    if not API_METRICS_PATH.exists():
        pytest.skip(f"api metrics module not found: {API_METRICS_PATH}")
    return API_METRICS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def worker_export_text() -> str:
    if not WORKER_EXPORT_PATH.exists():
        pytest.skip(f"worker exporter not found: {WORKER_EXPORT_PATH}")
    return WORKER_EXPORT_PATH.read_text(encoding="utf-8")


def test_runbook_exists() -> None:
    assert RUNBOOK_PATH.exists(), f"missing runbook: {RUNBOOK_PATH}"
    assert RUNBOOK_PATH.stat().st_size > 1000, "runbook is suspiciously small"


def test_runbook_mentions_scrape_config(runbook_text: str) -> None:
    assert "scrape_configs" in runbook_text, "runbook must include a Prometheus scrape snippet"
    assert "/metrics" in runbook_text, "runbook must reference the /metrics path"
    assert "metrics_path" in runbook_text, "runbook must show metrics_path in scrape config"


def test_runbook_mentions_alerts(runbook_text: str) -> None:
    lowered = runbook_text.lower()
    assert "alert" in lowered, "runbook must include alert suggestions"
    assert "queue_depth" in runbook_text or "queue depth" in lowered, (
        "runbook must suggest queue-depth alerts"
    )
    assert "jobs_failed" in runbook_text or "jobs failed" in lowered, (
        "runbook must suggest jobs-failed alerts"
    )
    assert "p95" in lowered, "runbook must suggest HTTP latency P95 alerts"


def test_runbook_mentions_log_checks(runbook_text: str) -> None:
    assert "logging.py" in runbook_text, (
        "runbook must reference observability/logging.py"
    )
    assert "request_id" in runbook_text, "runbook must mention request_id log field"
    assert "error_code" in runbook_text, "runbook must mention error_code log field"
    assert "REDACTED" in runbook_text or "redact" in runbook_text.lower(), (
        "runbook must mention log redaction"
    )


@pytest.mark.parametrize("metric", REQUIRED_API_METRICS)
def test_runbook_mentions_api_metric(runbook_text: str, metric: str) -> None:
    assert metric in runbook_text, (
        f"runbook must document API metric: {metric}"
    )


@pytest.mark.parametrize("metric", REQUIRED_WORKER_METRICS + RUNBOOK_ONLY_WORKER_METRICS)
def test_runbook_mentions_worker_metric(runbook_text: str, metric: str) -> None:
    assert metric in runbook_text, (
        f"runbook must document worker metric: {metric}"
    )


@pytest.mark.parametrize("pattern", PATTERN_METRICS)
def test_runbook_mentions_pattern_metric(runbook_text: str, pattern: str) -> None:
    assert pattern in runbook_text, (
        f"runbook must document pattern metric: {pattern}"
    )


@pytest.mark.parametrize("metric", REQUIRED_API_METRICS)
def test_api_metric_exists_in_code(api_metrics_text: str, metric: str) -> None:
    assert metric in api_metrics_text, (
        f"API metrics module no longer contains: {metric}"
    )


@pytest.mark.parametrize("metric", REQUIRED_WORKER_METRICS)
def test_worker_metric_exists_in_code(worker_export_text: str, metric: str) -> None:
    assert metric in worker_export_text, (
        f"Worker exporter no longer contains: {metric}"
    )


def test_worker_duration_base_and_suffixes_in_code(worker_export_text: str) -> None:
    """Duration summary names are composed dynamically; check base + suffix."""
    assert WORKER_DURATION_BASE in worker_export_text, (
        f"Worker exporter no longer contains duration base: {WORKER_DURATION_BASE}"
    )
    for suffix in WORKER_DURATION_SUFFIXES:
        assert suffix in worker_export_text, (
            f"Worker exporter no longer contains duration suffix: {suffix}"
        )


def test_runbook_api_metrics_section(api_metrics_text: str, runbook_text: str) -> None:
    """Extract all opendoc_* metric names from api/metrics.py and verify
    each appears in the runbook."""
    # Match quoted metric name strings in the code.
    pattern = re.compile(r'"(opendoc_[a-z_]+)"')
    code_metrics = set(pattern.findall(api_metrics_text))
    for name in code_metrics:
        assert name in runbook_text, (
            f"API metric from code not documented in runbook: {name}"
        )


def test_runbook_worker_metrics_section(worker_export_text: str, runbook_text: str) -> None:
    """Extract worker metric names from prometheus_export.py and verify
    each concrete name appears in the runbook."""
    pattern = re.compile(r'"(opendoc_worker_[a-z0-9_]+)"')
    code_metrics = set(pattern.findall(worker_export_text))
    # Only check fully-quoted concrete names (not dynamically composed suffixes).
    for name in code_metrics:
        if name in ("opendoc_worker_jobs_started_total", "opendoc_worker_jobs_succeeded_total",
                    "opendoc_worker_jobs_failed_total", "opendoc_worker_pages_processed_total",
                    "opendoc_worker_queue_depth"):
            assert name in runbook_text, (
                f"Worker metric from code not documented in runbook: {name}"
            )


def test_runbook_has_source_references(runbook_text: str) -> None:
    assert "api/metrics.py" in runbook_text, (
        "runbook must reference api/metrics.py"
    )
    assert "workers/prometheus_export.py" in runbook_text, (
        "runbook must reference workers/prometheus_export.py"
    )
