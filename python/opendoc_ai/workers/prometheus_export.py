"""Prometheus text-format exporter for worker metrics.

Renders a :class:`opendoc_ai.workers.metrics.WorkerMetrics` snapshot into
Prometheus exposition format (text/plain, version 0.0.4). Metric names are
prefixed with ``opendoc_worker_`` to avoid collisions with other registries.

Usage
-----
>>> from opendoc_ai.workers.metrics import get_worker_metrics
>>> from opendoc_ai.workers.prometheus_export import render_worker_metrics
>>> snap = get_worker_metrics().snapshot()
>>> print(render_worker_metrics(snap, queue_depth=3))
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["render_worker_metrics"]

# Prometheus metric-name safe character class for the stage fragment.
_METRIC_NAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_]")


def _sanitize_name_fragment(fragment: str) -> str:
    """Coerce an arbitrary string into a Prometheus metric-name fragment."""
    cleaned = _METRIC_NAME_UNSAFE.sub("_", fragment)
    if not cleaned:
        cleaned = "_"
    if cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def _fmt_labels(labels: dict[str, str]) -> str:
    """Format Prometheus label set as ``{k="v",...}`` or empty string."""
    if not labels:
        return ""
    parts = [f'{k}="{v}"' for k, v in sorted(labels.items())]
    return "{" + ",".join(parts) + "}"


def _render_counter(
    lines: list[str],
    name: str,
    help_text: str,
    value: int,
    labels: dict[str, str] | None = None,
) -> None:
    """Append HELP, TYPE, and one sample line for a counter metric."""
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} counter")
    lbl = _fmt_labels(labels or {})
    lines.append(f"{name}{lbl} {value}")


def _render_gauge(
    lines: list[str],
    name: str,
    help_text: str,
    value: float,
    labels: dict[str, str] | None = None,
) -> None:
    """Append HELP, TYPE, and one sample line for a gauge metric."""
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} gauge")
    # Render integral floats (e.g. queue depth 0/42) without a trailing ".0"
    if isinstance(value, float) and value.is_integer():
        rendered: float | int = int(value)
    else:
        rendered = value
    lbl = _fmt_labels(labels or {})
    lines.append(f"{name}{lbl} {rendered}")


def _render_summary(
    lines: list[str],
    base_name: str,
    help_text: str,
    summary: dict[str, Any],
    labels: dict[str, str] | None = None,
) -> None:
    """Render duration summary fields as individual gauges.

    Prometheus summaries normally expose ``_count`` and ``_sum`` plus
    quantiles, but for simplicity each stat is emitted as a separate gauge
    so the values are immediately visible without needing histogram buckets.
    """
    if summary["count"] == 0:
        return

    lbl_base = labels or {}

    # Emit count and sum as counters
    lines.append(f"# HELP {base_name}_count {help_text} (number of samples)")
    lines.append(f"# TYPE {base_name}_count gauge")
    lines.append(f"{base_name}_count{_fmt_labels(lbl_base)} {summary['count']}")

    lines.append(f"# HELP {base_name}_total_ms {help_text} (total ms)")
    lines.append(f"# TYPE {base_name}_total_ms gauge")
    lines.append(f"{base_name}_total_ms{_fmt_labels(lbl_base)} {summary['total_ms']}")

    lines.append(f"# HELP {base_name}_mean_ms {help_text} (mean ms)")
    lines.append(f"# TYPE {base_name}_mean_ms gauge")
    lines.append(f"{base_name}_mean_ms{_fmt_labels(lbl_base)} {summary['mean_ms']}")

    lines.append(f"# HELP {base_name}_min_ms {help_text} (min ms)")
    lines.append(f"# TYPE {base_name}_min_ms gauge")
    lines.append(f"{base_name}_min_ms{_fmt_labels(lbl_base)} {summary['min_ms']}")

    lines.append(f"# HELP {base_name}_max_ms {help_text} (max ms)")
    lines.append(f"# TYPE {base_name}_max_ms gauge")
    lines.append(f"{base_name}_max_ms{_fmt_labels(lbl_base)} {summary['max_ms']}")

    lines.append(f"# HELP {base_name}_p50_ms {help_text} (p50 ms)")
    lines.append(f"# TYPE {base_name}_p50_ms gauge")
    lines.append(f"{base_name}_p50_ms{_fmt_labels(lbl_base)} {summary['p50_ms']}")

    lines.append(f"# HELP {base_name}_p95_ms {help_text} (p95 ms)")
    lines.append(f"# TYPE {base_name}_p95_ms gauge")
    lines.append(f"{base_name}_p95_ms{_fmt_labels(lbl_base)} {summary['p95_ms']}")


def render_worker_metrics(
    worker_metrics: dict[str, Any],
    queue_depth: int | None = None,
) -> str:
    """Render a WorkerMetrics snapshot into Prometheus text format.

    Args:
        worker_metrics: The dict returned by
            :meth:`opendoc_ai.workers.metrics.WorkerMetrics.snapshot`.
        queue_depth: Optional current queue depth to expose as a gauge.

    Returns:
        A string in Prometheus exposition format (one trailing newline).
    """
    lines: list[str] = []
    counters = worker_metrics.get("counters", {})
    durations = worker_metrics.get("durations", {})

    # -- job counters -------------------------------------------------------
    _render_counter(
        lines,
        "opendoc_worker_jobs_started_total",
        "Total jobs started",
        counters.get("jobs_started", 0),
    )
    _render_counter(
        lines,
        "opendoc_worker_jobs_succeeded_total",
        "Total jobs succeeded",
        counters.get("jobs_succeeded", 0),
    )
    _render_counter(
        lines,
        "opendoc_worker_jobs_failed_total",
        "Total jobs failed",
        counters.get("jobs_failed", 0),
    )
    _render_counter(
        lines,
        "opendoc_worker_pages_processed_total",
        "Total pages processed",
        counters.get("pages_processed", 0),
    )

    # -- overall duration summary -------------------------------------------
    overall = durations.get("overall", {})
    _render_summary(
        lines,
        "opendoc_worker_duration",
        "Overall job duration",
        overall,
    )

    # -- per-stage duration summaries ---------------------------------------
    stages = durations.get("stages", {})
    for stage, summary in sorted(stages.items()):
        stage_fragment = _sanitize_name_fragment(stage)
        _render_summary(
            lines,
            f"opendoc_worker_stage_{stage_fragment}",
            f"Duration for stage {stage}",
            summary,
            labels={"stage": stage},
        )

    # -- optional queue depth -----------------------------------------------
    if queue_depth is not None:
        _render_gauge(
            lines,
            "opendoc_worker_queue_depth",
            "Current queue depth",
            float(queue_depth),
        )

    return "\n".join(lines) + "\n"
