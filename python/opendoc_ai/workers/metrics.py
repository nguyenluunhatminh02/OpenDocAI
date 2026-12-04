"""In-process worker metrics collection.

A tiny, dependency-free metrics registry for the background worker. It tracks
job lifecycle counters, the number of pages processed, and per-stage duration
samples so a worker (or an embedding host) can expose latency percentiles
without pulling in Prometheus or another external dependency.

Design notes
------------
- All public mutators are guarded by a single ``threading.Lock``. This is
  "thread-safe-ish": individual operations are atomic, and ``snapshot()``
  returns a consistent copy, but there is no cross-call transaction. That is
  sufficient for counters and latency samples in a single process.
- Durations are stored as raw samples (milliseconds). Percentiles use the
  linear-interpolation method (the same convention as ``numpy.percentile``'s
  default), computed over a sorted copy of the samples.
- ``max_samples`` optionally bounds each stage's sample buffer to the most
  recent N observations, keeping memory flat on long-lived workers. When unset
  the buffer grows without bound.

The module exports a process-wide default instance via
:func:`get_worker_metrics`. Callers such as the worker loop can record events
there and read a JSON-serialisable view with :meth:`WorkerMetrics.snapshot`.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from typing import Any

__all__ = ["WorkerMetrics", "get_worker_metrics"]

# Percentiles reported in every duration summary.
_PERCENTILES = (50, 95)

# Counter names tracked by the registry, in snapshot order.
_COUNTER_NAMES = (
    "jobs_started",
    "jobs_succeeded",
    "jobs_failed",
    "pages_processed",
)


def _percentile(ordered: list[float], pct: float) -> float:
    """Return the ``pct`` percentile of an already sorted, non-empty list.

    Uses linear interpolation between the two closest ranks, matching the
    default behaviour of ``numpy.percentile``.
    """
    n = len(ordered)
    if n == 0:
        return 0.0
    if n == 1:
        return float(ordered[0])

    rank = (n - 1) * (pct / 100.0)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return float(ordered[lower])

    weight = rank - lower
    return float(ordered[lower] * (1.0 - weight) + ordered[upper] * weight)


def _duration_summary(samples: list[float]) -> dict[str, Any]:
    """Summarise a list of duration samples (milliseconds)."""
    count = len(samples)
    if count == 0:
        return {
            "count": 0,
            "total_ms": 0.0,
            "mean_ms": 0.0,
            "min_ms": 0.0,
            "max_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
        }

    ordered = sorted(samples)
    total = float(sum(ordered))
    return {
        "count": count,
        "total_ms": total,
        "mean_ms": total / count,
        "min_ms": float(ordered[0]),
        "max_ms": float(ordered[-1]),
        "p50_ms": _percentile(ordered, 50),
        "p95_ms": _percentile(ordered, 95),
    }


class WorkerMetrics:
    """Thread-safe-ish registry of worker counters and stage latencies.

    Example
    -------
    >>> metrics = WorkerMetrics()
    >>> metrics.record_job_started()
    >>> metrics.record_duration("extract", 123.4)
    >>> metrics.record_job(success=True, pages=3)
    >>> snap = metrics.snapshot()
    >>> snap["counters"]["jobs_started"]
    2
    """

    def __init__(self, *, max_samples: int | None = None) -> None:
        """Create an empty registry.

        Args:
            max_samples: If given, keep at most this many duration samples per
                stage (most recent). ``None`` (default) keeps every sample.
                Must be a positive integer when provided.
        """
        if max_samples is not None and max_samples <= 0:
            raise ValueError("max_samples must be a positive integer or None")

        self._lock = threading.Lock()
        self._counters: dict[str, int] = {name: 0 for name in _COUNTER_NAMES}
        # stage -> deque of duration samples (ms).
        self._durations: dict[str, deque[float]] = {}
        self._max_samples = max_samples

    # -- counters ---------------------------------------------------------

    def _increment(self, name: str, amount: int) -> None:
        if amount < 0:
            raise ValueError(f"{name} increment must be >= 0, got {amount}")
        if amount == 0:
            return
        with self._lock:
            self._counters[name] += amount

    def record_job_started(self, count: int = 1) -> None:
        """Increment ``jobs_started`` by ``count`` (default 1)."""
        self._increment("jobs_started", count)

    def record_job_succeeded(self, count: int = 1) -> None:
        """Increment ``jobs_succeeded`` by ``count`` (default 1)."""
        self._increment("jobs_succeeded", count)

    def record_job_failed(self, count: int = 1) -> None:
        """Increment ``jobs_failed`` by ``count`` (default 1)."""
        self._increment("jobs_failed", count)

    def record_pages_processed(self, pages: int) -> None:
        """Add ``pages`` to the ``pages_processed`` counter."""
        self._increment("pages_processed", pages)

    def record_job(self, *, success: bool, pages: int = 0) -> None:
        """Record a completed job in one call.

        Increments ``jobs_started`` plus ``jobs_succeeded`` (or
        ``jobs_failed``) and adds ``pages`` to ``pages_processed``. This is the
        convenience entry point for a worker that wraps a run in a
        try/except.

        Args:
            success: Whether the job completed successfully.
            pages: Number of pages processed by the job (>= 0).
        """
        self.record_job_started()
        if success:
            self.record_job_succeeded()
        else:
            self.record_job_failed()
        self.record_pages_processed(pages)

    # -- durations --------------------------------------------------------

    def record_duration(self, stage: str, ms: float) -> None:
        """Record one duration sample ``ms`` (milliseconds) for ``stage``.

        Args:
            stage: Non-empty stage label, e.g. ``"extract"`` or ``"ocr"``.
            ms: Elapsed time in milliseconds; must be finite and >= 0.

        Raises:
            ValueError: If ``stage`` is empty or ``ms`` is negative / not
                finite.
            TypeError: If ``stage`` is not a string.
        """
        if not isinstance(stage, str):
            raise TypeError(f"stage must be a string, got {type(stage).__name__}")
        if not stage.strip():
            raise ValueError("stage must be a non-empty string")
        if not isinstance(ms, (int, float)) or isinstance(ms, bool):
            raise TypeError(f"ms must be a number, got {type(ms).__name__}")
        value = float(ms)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError(f"ms must be a finite value >= 0, got {ms}")

        with self._lock:
            samples = self._durations.get(stage)
            if samples is None:
                samples = deque(maxlen=self._max_samples)
                self._durations[stage] = samples
            samples.append(value)

    # -- observation ------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return a consistent, JSON-serialisable view of the metrics.

        Structure::

            {
              "counters": {
                "jobs_started": int, "jobs_succeeded": int,
                "jobs_failed": int, "pages_processed": int,
              },
              "durations": {
                "overall": {count, total_ms, mean_ms, min_ms, max_ms,
                            p50_ms, p95_ms},
                "stages": {stage: {same summary fields}},
              },
            }

        Empty duration buffers report all-zero summaries with ``count == 0``.
        """
        with self._lock:
            counters = dict(self._counters)
            stages = {stage: list(samples) for stage, samples in self._durations.items()}

        overall: list[float] = []
        for samples in stages.values():
            overall.extend(samples)

        return {
            "counters": counters,
            "durations": {
                "overall": _duration_summary(overall),
                "stages": {
                    stage: _duration_summary(samples)
                    for stage, samples in sorted(stages.items())
                },
            },
        }

    def reset(self) -> None:
        """Clear all counters and duration samples."""
        with self._lock:
            for name in _COUNTER_NAMES:
                self._counters[name] = 0
            self._durations.clear()


# Process-wide default registry used by the worker loop / API integration.
_DEFAULT_METRICS = WorkerMetrics()


def get_worker_metrics() -> WorkerMetrics:
    """Return the process-wide :class:`WorkerMetrics` instance."""
    return _DEFAULT_METRICS
