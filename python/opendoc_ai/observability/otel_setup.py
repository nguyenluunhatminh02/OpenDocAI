"""OpenTelemetry setup helpers (Master Plan §19.3).

OpenTelemetry is an optional dependency. This module import-guards the SDK,
the OTLP exporter and the FastAPI instrumentation so callers can use it
unconditionally:

- :func:`setup_tracing` configures an OTLP trace exporter only when the
  OpenTelemetry SDK **and** exporter are installed *and* an endpoint is
  given. Otherwise it is a strict no-op returning ``False`` — with an
  unset/empty endpoint nothing is configured or registered (no side
  effects).
- :func:`instrument_fastapi` attaches FastAPI instrumentation when
  ``opentelemetry-instrumentation-fastapi`` is installed, else no-op.
- :func:`sanitize_attributes` drops span-attribute keys that may carry
  document content (``text`` / ``content`` / ``payload``) before they reach
  a tracer — spans must never contain raw document text or PII.

Usage::

    import os

    from opendoc_ai.observability.otel_setup import (
        instrument_fastapi,
        sanitize_attributes,
        setup_tracing,
    )

    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if setup_tracing("opendoc-ai", endpoint=endpoint):
        instrument_fastapi(app)
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

__all__ = [
    "OTEL_SDK_AVAILABLE",
    "instrument_fastapi",
    "sanitize_attributes",
    "setup_tracing",
]

# Attribute keys whose name suggests raw document content or request
# payloads. Matching is a case-insensitive substring test, so ``page_text``,
# ``textContent`` and ``request_payload`` are all dropped (conservative on
# purpose: better to lose an attribute than leak document text).
_FORBIDDEN_KEY_RE = re.compile(r"text|content|payload", re.IGNORECASE)

OTEL_SDK_AVAILABLE = False

# Populated only when the full OTLP stack (API + SDK + exporter) imports.
_trace_api: Any = None
_Resource: Any = None
_TracerProvider: Any = None
_BatchSpanProcessor: Any = None
_OTLPSpanExporter: Any = None

# Populated only when the FastAPI instrumentation package imports.
_FastAPIInstrumentor: Any = None

try:
    from opentelemetry import trace as _trace_api
    from opentelemetry.exporter.otlp.proto.trace_exporter import (
        OTLPSpanExporter as _OTLPSpanExporter,
    )
    from opentelemetry.sdk.resources import Resource as _Resource
    from opentelemetry.sdk.trace import TracerProvider as _TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor as _BatchSpanProcessor,
    )

    OTEL_SDK_AVAILABLE = True
except Exception:  # noqa: BLE001  (optional dependency — any failure == absent)
    _trace_api = None
    _Resource = None
    _TracerProvider = None
    _BatchSpanProcessor = None
    _OTLPSpanExporter = None
    OTEL_SDK_AVAILABLE = False

try:
    from opentelemetry.instrumentation.fastapi import (
        FastAPIInstrumentor as _FastAPIInstrumentor,
    )
except Exception:  # noqa: BLE001  (optional dependency — any failure == absent)
    _FastAPIInstrumentor = None


def setup_tracing(service_name: str, *, endpoint: str | None = None) -> bool:
    """Configure OTLP trace export for *service_name*.

    Returns ``True`` when a tracer provider with an OTLP exporter was
    configured, ``False`` otherwise. Configuration is attempted only when
    *endpoint* is a non-empty string **and** the OpenTelemetry SDK and
    OTLP exporter are importable; with no *endpoint* this is a strict
    no-op (nothing imported, configured or registered).

    The endpoint is stripped and passed through verbatim (e.g.
    ``http://localhost:4318/v1/traces``); callers may source it from
    ``OTEL_EXPORTER_OTLP_ENDPOINT`` themselves.
    """
    cleaned = (endpoint or "").strip()
    if not cleaned:
        return False
    return _configure_otlp(service_name, cleaned)


def _configure_otlp(service_name: str, endpoint: str) -> bool:
    if not OTEL_SDK_AVAILABLE:
        return False
    try:
        resource = _Resource.create({"service.name": service_name})
        provider = _TracerProvider(resource=resource)
        exporter = _OTLPSpanExporter(endpoint=endpoint)
        provider.add_span_processor(_BatchSpanProcessor(exporter))
        _trace_api.set_tracer_provider(provider)
    except Exception:  # noqa: BLE001  (guard: never break the caller)
        return False
    return True


def instrument_fastapi(app: Any) -> bool:
    """Attach OpenTelemetry FastAPI instrumentation to *app*.

    Returns ``True`` when instrumentation was applied, ``False`` when the
    instrumentation package is not installed or instrumentation fails —
    the app is left untouched either way.
    """
    if _FastAPIInstrumentor is None:
        return False
    try:
        _FastAPIInstrumentor.instrument_app(app)
    except Exception:  # noqa: BLE001  (guard: never break the caller)
        return False
    return True


def sanitize_attributes(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Return *attributes* without keys that may hold document content.

    Keys whose name contains ``text``, ``content`` or ``payload``
    (case-insensitive substring — e.g. ``page_text``, ``textContent``,
    ``request_payload``) are dropped, including inside nested dicts and
    lists, so raw document text or request bodies never reach a span.
    All other keys pass through unchanged and the input mapping is never
    mutated.
    """
    cleaned: dict[str, Any] = {}
    for key, value in attributes.items():
        name = str(key)
        if _FORBIDDEN_KEY_RE.search(name):
            continue
        cleaned[name] = _sanitize_attr_value(value)
    return cleaned


def _sanitize_attr_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return sanitize_attributes(value)
    if isinstance(value, (list, tuple)):
        return [_sanitize_attr_value(item) for item in value]
    return value
