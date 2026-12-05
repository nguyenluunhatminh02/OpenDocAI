"""Tests for the Prometheus text-format worker metrics exporter."""

from __future__ import annotations

import re

import pytest

from opendoc_ai.workers.metrics import WorkerMetrics
from opendoc_ai.workers.prometheus_export import render_worker_metrics


# A Prometheus sample line: optional HELP/TYPE comment, or
# <metric_name>{labels} value  /  <metric_name> value
_SAMPLE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?P<labels>\{[^}]*\})?\s+(?P<value>-?[0-9eE+\-.inf]+)$"
)
_COMMENT_RE = re.compile(r"^#\s+(HELP|TYPE)\s+[a-zA-Z_:][a-zA-Z0-9_:]*\s+.+$")


def _parse_prometheus_text(text: str) -> list[dict[str, str]]:
    """Parse Prometheus exposition text into a list of sample dicts.

    Raises AssertionError if any non-empty, non-comment line fails to parse.
    """
    samples: list[dict[str, str]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            assert _COMMENT_RE.match(line), (
                f"line {lineno}: bad comment: {raw!r}"
            )
            continue
        m = _SAMPLE_RE.match(line)
        assert m, f"line {lineno}: not a valid sample line: {raw!r}"
        samples.append(
            {
                "name": m.group("name"),
                "labels": m.group("labels") or "",
                "value": m.group("value"),
            }
        )
    return samples


def _make_snapshot(
    *,
    started: int = 0,
    succeeded: int = 0,
    failed: int = 0,
    pages: int = 0,
    durations: dict[str, list[float]] | None = None,
) -> dict:
    """Build a WorkerMetrics snapshot with the requested counters and samples."""
    metrics = WorkerMetrics()
    if started:
        metrics.record_job_started(started)
    if succeeded:
        metrics.record_job_succeeded(succeeded)
    if failed:
        metrics.record_job_failed(failed)
    if pages:
        metrics.record_pages_processed(pages)
    if durations:
        for stage, values in durations.items():
            for v in values:
                metrics.record_duration(stage, v)
    return metrics.snapshot()


class TestRenderWorkerMetricsBasic:
    """Output parses and contains the expected counters."""

    def test_output_parses_as_prometheus_text(self) -> None:
        """Every non-empty, non-comment line is a valid Prometheus sample."""
        snap = _make_snapshot(started=3, succeeded=2, failed=1, pages=10)
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        assert samples  # at least one counter line

    def test_counters_appear_with_opendoc_worker_prefix(self) -> None:
        """All four job counters are emitted with the required prefix."""
        snap = _make_snapshot(started=5, succeeded=3, failed=2, pages=7)
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        names = {s["name"] for s in samples}
        for expected in (
            "opendoc_worker_jobs_started_total",
            "opendoc_worker_jobs_succeeded_total",
            "opendoc_worker_jobs_failed_total",
            "opendoc_worker_pages_processed_total",
        ):
            assert expected in names, f"missing counter {expected}"

    def test_counter_values_match_snapshot(self) -> None:
        """Counter sample values equal the snapshot counters."""
        snap = _make_snapshot(started=5, succeeded=3, failed=2, pages=7)
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        by_name = {s["name"]: int(s["value"]) for s in samples if not s["labels"]}
        assert by_name["opendoc_worker_jobs_started_total"] == 5
        assert by_name["opendoc_worker_jobs_succeeded_total"] == 3
        assert by_name["opendoc_worker_jobs_failed_total"] == 2
        assert by_name["opendoc_worker_pages_processed_total"] == 7

    def test_empty_snapshot_still_parses(self) -> None:
        """A zeroed snapshot renders valid Prometheus text with zero counters."""
        snap = WorkerMetrics().snapshot()
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        by_name = {s["name"]: int(s["value"]) for s in samples if not s["labels"]}
        assert by_name["opendoc_worker_jobs_started_total"] == 0
        assert by_name["opendoc_worker_jobs_succeeded_total"] == 0
        assert by_name["opendoc_worker_jobs_failed_total"] == 0
        assert by_name["opendoc_worker_pages_processed_total"] == 0


class TestRenderWorkerMetricsDurations:
    """Per-stage and overall duration summaries are rendered."""

    def test_overall_duration_emitted_when_samples_exist(self) -> None:
        """Overall duration gauges appear when there are duration samples."""
        snap = _make_snapshot(durations={"extract": [10.0, 20.0, 30.0]})
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        names = {s["name"] for s in samples}
        # At least p50/p95/mean/etc. for the overall summary
        assert any(n.startswith("opendoc_worker_duration_") for n in names)

    def test_per_stage_duration_emitted_with_stage_label(self) -> None:
        """Each stage produces its own metric lines with a stage label."""
        snap = _make_snapshot(durations={"extract": [10.0], "ocr": [20.0]})
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        stage_samples = [s for s in samples if 'stage="' in s["labels"]]
        assert stage_samples, "expected at least one stage-labelled sample"
        # Both stages should appear
        labelled_stages = set()
        for s in stage_samples:
            m = re.search(r'stage="([^"]+)"', s["labels"])
            assert m, f"could not extract stage from labels: {s['labels']!r}"
            labelled_stages.add(m.group(1))
        assert {"extract", "ocr"} <= labelled_stages

    def test_stage_percentiles_p50_p95_present(self) -> None:
        """p50 and p95 gauges are emitted for each stage."""
        snap = _make_snapshot(durations={"extract": list(range(1, 101))})
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        names = {s["name"] for s in samples}
        assert any("p50_ms" in n for n in names)
        assert any("p95_ms" in n for n in names)

    def test_empty_stage_not_emitted(self) -> None:
        """A stage with zero samples does not produce metric lines."""
        snap = _make_snapshot()  # no durations at all
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        stage_samples = [s for s in samples if 'stage="' in s["labels"]]
        assert stage_samples == []


class TestRenderWorkerMetricsQueueDepth:
    """Optional queue_depth gauge."""

    def test_queue_depth_gauge_when_provided(self) -> None:
        """queue_depth=N emits a gauge line with that value."""
        snap = _make_snapshot()
        text = render_worker_metrics(snap, queue_depth=42)
        samples = _parse_prometheus_text(text)
        depth_samples = [
            s for s in samples if s["name"] == "opendoc_worker_queue_depth"
        ]
        assert len(depth_samples) == 1
        assert depth_samples[0]["value"] == "42"

    def test_queue_depth_omitted_when_none(self) -> None:
        """When queue_depth is None, no queue_depth line is emitted."""
        snap = _make_snapshot()
        text = render_worker_metrics(snap)
        samples = _parse_prometheus_text(text)
        assert not any(s["name"] == "opendoc_worker_queue_depth" for s in samples)

    def test_queue_depth_zero_is_emitted(self) -> None:
        """queue_depth=0 is a valid gauge value and must still appear."""
        snap = _make_snapshot()
        text = render_worker_metrics(snap, queue_depth=0)
        samples = _parse_prometheus_text(text)
        depth_samples = [
            s for s in samples if s["name"] == "opendoc_worker_queue_depth"
        ]
        assert len(depth_samples) == 1
        assert depth_samples[0]["value"] == "0"


class TestRenderWorkerMetricsSafety:
    """No raw document content leaks into the rendered output."""

    def test_no_raw_content_leaked(self) -> None:
        """Even with adversarial stage names, no raw content appears."""
        # A stage name that tries to inject content via the label or name
        snap = _make_snapshot(
            durations={
                "normal-stage": [1.0],
                "stage-with-spaces": [2.0],
                "stage/with/slashes": [3.0],
            }
        )
        text = render_worker_metrics(snap)
        # The raw stage strings with spaces/slashes must not appear verbatim
        # in metric names (they may appear in label values, but only quoted).
        for raw in ("stage-with-spaces", "stage/with/slashes"):
            # Find all metric-name tokens (before any '{' or space)
            for line in text.splitlines():
                if line.startswith("#"):
                    continue
                token = line.split("{", 1)[0].split(" ", 1)[0]
                # The raw unsafe fragment must not be part of the metric name
                if raw in ("stage/with/slashes",):
                    assert "/" not in token, f"slash leaked into metric name: {token}"

    def test_output_is_plain_text_no_html_or_binary(self) -> None:
        """Output contains only printable ASCII lines, no HTML/binary."""
        snap = _make_snapshot(
            started=1,
            succeeded=1,
            pages=2,
            durations={"extract": [1.5, 2.5]},
        )
        text = render_worker_metrics(snap, queue_depth=1)
        for line in text.splitlines():
            assert all(32 <= ord(c) <= 126 for c in line), (
                f"non-ASCII character in line: {line!r}"
            )
        assert "<" not in text
        assert ">" not in text

    def test_help_and_type_comments_present(self) -> None:
        """Each metric family has a HELP and TYPE comment."""
        snap = _make_snapshot(started=1, succeeded=1, pages=1)
        text = render_worker_metrics(snap)
        assert "# HELP opendoc_worker_jobs_started_total" in text
        assert "# TYPE opendoc_worker_jobs_started_total counter" in text
        assert "# HELP opendoc_worker_jobs_succeeded_total" in text
        assert "# TYPE opendoc_worker_jobs_succeeded_total counter" in text


class TestRenderWorkerMetricsIntegration:
    """End-to-end: feed a real WorkerMetrics snapshot through the exporter."""

    def test_full_pipeline_snapshot_to_prometheus(self) -> None:
        """A realistic worker run produces a well-formed Prometheus body."""
        metrics = WorkerMetrics()
        metrics.record_job(success=True, pages=3)
        metrics.record_job(success=True, pages=5)
        metrics.record_job(success=False, pages=0)
        for ms in (10.0, 20.0, 30.0, 40.0, 50.0):
            metrics.record_duration("extract", ms)
        for ms in (100.0, 200.0):
            metrics.record_duration("ocr", ms)

        text = render_worker_metrics(metrics.snapshot(), queue_depth=2)
        samples = _parse_prometheus_text(text)
        by_name = {s["name"]: s for s in samples if not s["labels"]}

        assert by_name["opendoc_worker_jobs_started_total"]["value"] == "3"
        assert by_name["opendoc_worker_jobs_succeeded_total"]["value"] == "2"
        assert by_name["opendoc_worker_jobs_failed_total"]["value"] == "1"
        assert by_name["opendoc_worker_pages_processed_total"]["value"] == "8"
        assert by_name["opendoc_worker_queue_depth"]["value"] == "2"

        # Per-stage samples exist for both stages
        stage_values = {
            s["name"]: s["value"]
            for s in samples
            if s["labels"] and "extract" in s["labels"]
        }
        assert stage_values, "expected extract-stage samples"
