"""Prometheus-text /metrics endpoint (Master Plan §19.2).

Exposes a process-wide metrics registry as Prometheus exposition format.
Counters tracked:

- ``opendoc_http_requests_total{method}`` - HTTP request count by method.
- ``opendoc_http_request_duration_seconds_count{method}`` - latency count.
- ``opendoc_http_request_duration_seconds_sum{method}`` - latency sum.
- ``opendoc_jobs_succeeded_total`` - worker jobs succeeded.
- ``opendoc_jobs_failed_total`` - worker jobs failed.
- ``opendoc_queue_depth`` - current queue depth (gauge).

The router is intentionally not mounted on ``app`` here; integration with
``api/app.py`` is done later to keep this module independently testable.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

__all__ = [
    "MetricsRegistry",
    "get_metrics_registry",
    "MetricsMiddleware",
    "router",
]


def _format_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{v}"' for k, v in sorted(labels.items())]
    return "{" + ",".join(parts) + "}"


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: dict[str, int] = {}
        self._latency_count: dict[str, int] = {}
        self._latency_sum: dict[str, float] = {}
        self._jobs_succeeded = 0
        self._jobs_failed = 0
        self._queue_depth = 0

    def record_request(self, method: str, duration_seconds: float) -> None:
        with self._lock:
            self._requests[method] = self._requests.get(method, 0) + 1
            self._latency_count[method] = self._latency_count.get(method, 0) + 1
            self._latency_sum[method] = self._latency_sum.get(method, 0.0) + float(duration_seconds)

    def record_job_succeeded(self, count: int = 1) -> None:
        with self._lock:
            self._jobs_succeeded += count

    def record_job_failed(self, count: int = 1) -> None:
        with self._lock:
            self._jobs_failed += count

    def set_queue_depth(self, depth: int) -> None:
        with self._lock:
            self._queue_depth = int(depth)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "requests": dict(self._requests),
                "latency_count": dict(self._latency_count),
                "latency_sum": dict(self._latency_sum),
                "jobs_succeeded": self._jobs_succeeded,
                "jobs_failed": self._jobs_failed,
                "queue_depth": self._queue_depth,
            }

    def render_prometheus(self) -> str:
        snap = self.snapshot()
        lines: list[str] = []

        lines.append("# HELP opendoc_http_requests_total Total HTTP requests.")
        lines.append("# TYPE opendoc_http_requests_total counter")
        for method in sorted(snap["requests"]):
            lines.append(
                f'opendoc_http_requests_total{{method="{method}"}} '
                f"{snap['requests'][method]}"
            )

        lines.append(
            "# HELP opendoc_http_request_duration_seconds HTTP request latency."
        )
        lines.append("# TYPE opendoc_http_request_duration_seconds summary")
        for method in sorted(snap["latency_count"]):
            lines.append(
                f'opendoc_http_request_duration_seconds_count{{method="{method}"}} '
                f"{snap['latency_count'][method]}"
            )
            lines.append(
                f'opendoc_http_request_duration_seconds_sum{{method="{method}"}} '
                f"{snap['latency_sum'][method]}"
            )

        lines.append("# HELP opendoc_jobs_succeeded_total Worker jobs succeeded.")
        lines.append("# TYPE opendoc_jobs_succeeded_total counter")
        lines.append(f"opendoc_jobs_succeeded_total {snap['jobs_succeeded']}")

        lines.append("# HELP opendoc_jobs_failed_total Worker jobs failed.")
        lines.append("# TYPE opendoc_jobs_failed_total counter")
        lines.append(f"opendoc_jobs_failed_total {snap['jobs_failed']}")

        lines.append("# HELP opendoc_queue_depth Current queue depth.")
        lines.append("# TYPE opendoc_queue_depth gauge")
        lines.append(f"opendoc_queue_depth {snap['queue_depth']}")

        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        with self._lock:
            self._requests.clear()
            self._latency_count.clear()
            self._latency_sum.clear()
            self._jobs_succeeded = 0
            self._jobs_failed = 0
            self._queue_depth = 0


_REGISTRY = MetricsRegistry()


def get_metrics_registry() -> MetricsRegistry:
    return _REGISTRY


class MetricsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, exclude_paths: tuple[str, ...] = ("/metrics",)):  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._exclude_paths = exclude_paths

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        if any(request.url.path == p or request.url.path.startswith(p + "/") for p in self._exclude_paths):
            return await call_next(request)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            duration = time.perf_counter() - start
            get_metrics_registry().record_request(request.method, duration)
        return response


router = APIRouter()


@router.get("/metrics")
def metrics() -> Response:
    body = get_metrics_registry().render_prometheus()
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
