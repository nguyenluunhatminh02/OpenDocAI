"""Tests for the in-process worker metrics registry."""

from __future__ import annotations

import threading

import pytest

from opendoc_ai.workers.metrics import WorkerMetrics, get_worker_metrics


def test_counters_accumulate_and_snapshot_sums() -> None:
    """Counter increments are reflected exactly in the snapshot."""
    metrics = WorkerMetrics()

    metrics.record_job_started()
    metrics.record_job_started(3)
    metrics.record_job_succeeded()
    metrics.record_job_failed(3)
    metrics.record_pages_processed(7)
    metrics.record_pages_processed(5)

    counters = metrics.snapshot()["counters"]
    assert counters["jobs_started"] == 4
    assert counters["jobs_succeeded"] == 1
    assert counters["jobs_failed"] == 3
    assert counters["pages_processed"] == 12
    # lifecycle invariant in this scenario: started == succeeded + failed
    assert counters["jobs_started"] == counters["jobs_succeeded"] + counters["jobs_failed"]


def test_record_job_convenience_updates_all_counters() -> None:
    """record_job() updates started, terminal outcome, and pages together."""
    metrics = WorkerMetrics()

    metrics.record_job(success=True, pages=4)
    metrics.record_job(success=False, pages=2)

    counters = metrics.snapshot()["counters"]
    assert counters["jobs_started"] == 2
    assert counters["jobs_succeeded"] == 1
    assert counters["jobs_failed"] == 1
    assert counters["pages_processed"] == 6


def test_record_duration_percentiles_are_sane() -> None:
    """Durations produce ordered, bounded stats and the right quartiles."""
    metrics = WorkerMetrics()
    # 1..100 ms gives deterministic p50/p95 under linear interpolation.
    for value in range(1, 101):
        metrics.record_duration("extract", float(value))

    summary = metrics.snapshot()["durations"]["stages"]["extract"]
    assert summary["count"] == 100
    assert summary["total_ms"] == pytest.approx(5050.0)
    assert summary["mean_ms"] == pytest.approx(50.5)
    assert summary["min_ms"] == 1.0
    assert summary["max_ms"] == 100.0
    # numpy-compatible linear interpolation
    assert summary["p50_ms"] == pytest.approx(50.5)
    assert summary["p95_ms"] == pytest.approx(95.05)
    assert summary["min_ms"] <= summary["p50_ms"] <= summary["p95_ms"] <= summary["max_ms"]


def test_snapshot_overall_and_per_stage_separation() -> None:
    """Overall duration rollup combines stages; stages stay independent."""
    metrics = WorkerMetrics()
    metrics.record_duration("extract", 10.0)
    metrics.record_duration("extract", 20.0)
    metrics.record_duration("ocr", 30.0)

    durations = metrics.snapshot()["durations"]
    stages = durations["stages"]

    assert set(stages) == {"extract", "ocr"}
    assert stages["extract"]["count"] == 2
    assert stages["extract"]["total_ms"] == pytest.approx(30.0)
    assert stages["ocr"]["count"] == 1
    assert stages["ocr"]["p50_ms"] == pytest.approx(30.0)

    overall = durations["overall"]
    assert overall["count"] == 3
    assert overall["total_ms"] == pytest.approx(60.0)
    assert overall["min_ms"] == 10.0
    assert overall["max_ms"] == 30.0


def test_empty_snapshot_is_zeroed() -> None:
    """A fresh registry reports zero counters and zeroed duration summaries."""
    metrics = WorkerMetrics()
    snap = metrics.snapshot()

    assert snap["counters"] == {
        "jobs_started": 0,
        "jobs_succeeded": 0,
        "jobs_failed": 0,
        "pages_processed": 0,
    }
    assert snap["durations"]["overall"]["count"] == 0
    assert snap["durations"]["overall"]["p95_ms"] == 0.0
    assert snap["durations"]["stages"] == {}


def test_invalid_inputs_rejected() -> None:
    """Bad durations and negative increments raise ValueError/TypeError."""
    metrics = WorkerMetrics()
    with pytest.raises(ValueError):
        metrics.record_duration("extract", -1.0)
    with pytest.raises(ValueError):
        metrics.record_duration("extract", float("nan"))
    with pytest.raises(ValueError):
        metrics.record_duration("  ", 1.0)
    with pytest.raises(ValueError):
        metrics.record_pages_processed(-1)
    with pytest.raises(ValueError):
        WorkerMetrics(max_samples=0)


def test_max_samples_bounds_stage_buffer() -> None:
    """max_samples keeps only the most recent duration samples."""
    metrics = WorkerMetrics(max_samples=3)
    for value in range(1, 11):
        metrics.record_duration("ocr", float(value))

    summary = metrics.snapshot()["durations"]["stages"]["ocr"]
    assert summary["count"] == 3
    assert summary["min_ms"] == 8.0
    assert summary["max_ms"] == 10.0


def test_thread_safe_counter_increments() -> None:
    """Concurrent increments from many threads do not lose updates."""
    metrics = WorkerMetrics()
    threads_count = 8
    per_thread = 500

    def worker() -> None:
        for _ in range(per_thread):
            metrics.record_job_started()
            metrics.record_pages_processed(1)
            metrics.record_duration("extract", 1.0)

    threads = [threading.Thread(target=worker) for _ in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    snap = metrics.snapshot()
    expected = threads_count * per_thread
    assert snap["counters"]["jobs_started"] == expected
    assert snap["counters"]["pages_processed"] == expected
    assert snap["durations"]["stages"]["extract"]["count"] == expected


def test_get_worker_metrics_returns_singleton() -> None:
    """The process-wide accessor always returns the same instance."""
    assert get_worker_metrics() is get_worker_metrics()
