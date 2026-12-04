"""Distributed tracing helpers (Master Plan §19.3).

OpenTelemetry is optional. This module import-guards the dependency and
exposes no-op fallbacks so the rest of the codebase can call tracing
helpers unconditionally. Span attributes must never include raw document
content or PII.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

__all__ = [
    "OTEL_AVAILABLE",
    "start_span",
    "span_context",
]

OTEL_AVAILABLE = False
_tracer: Any = None

try:
    from opentelemetry import trace  # type: ignore[import-not-found]
    _tracer = trace.get_tracer("opendoc_ai")
    OTEL_AVAILABLE = True
except Exception:
    _tracer = None


class _NoopSpan:
    def __enter__(self) -> "_NoopSpan":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_status(self, status: Any) -> None:
        return None

    def record_exception(self, exc: BaseException) -> None:
        return None


@contextmanager
def start_span(name: str, **attributes: Any) -> Iterator[Any]:
    if OTEL_AVAILABLE and _tracer is not None:
        with _tracer.start_as_current_span(name) as span:
            for key, value in attributes.items():
                span.set_attribute(key, value)
            yield span
    else:
        yield _NoopSpan()


@contextmanager
def span_context(name: str, **attributes: Any) -> Iterator[Any]:
    with start_span(name, **attributes) as span:
        yield span
