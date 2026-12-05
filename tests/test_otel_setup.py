"""Tests for OpenTelemetry setup helpers (opendoc_ai.observability.otel_setup).

OpenTelemetry is optional: every test that needs the real SDK/exporter uses
``pytest.importorskip`` and skips cleanly when the package is absent, so this
module passes on a bare install.
"""

from __future__ import annotations

import importlib.util

import pytest

from opendoc_ai.observability.otel_setup import (
    OTEL_SDK_AVAILABLE,
    instrument_fastapi,
    sanitize_attributes,
    setup_tracing,
)


class TestSanitizeAttributes:
    """sanitize_attributes drops keys matching text|content|payload."""

    def test_drops_text_key(self):
        attrs = {"document_id": "doc_1", "text": "sensitive content"}
        result = sanitize_attributes(attrs)
        assert "text" not in result
        assert result["document_id"] == "doc_1"

    def test_drops_content_key(self):
        attrs = {"page_count": 5, "content": "raw document text"}
        result = sanitize_attributes(attrs)
        assert "content" not in result
        assert result["page_count"] == 5

    def test_drops_payload_key(self):
        attrs = {"request_id": "req_1", "payload": {"data": "sensitive"}}
        result = sanitize_attributes(attrs)
        assert "payload" not in result
        assert result["request_id"] == "req_1"

    def test_case_insensitive_matching(self):
        attrs = {
            "page_text": "text data",
            "textContent": "more text",
            "request_payload": "body",
            "document_id": "doc_1",
        }
        result = sanitize_attributes(attrs)
        assert "page_text" not in result
        assert "textContent" not in result
        assert "request_payload" not in result
        assert result["document_id"] == "doc_1"

    def test_nested_dict_sanitization(self):
        attrs = {
            "document_id": "doc_1",
            "metadata": {
                "text": "nested text",
                "author": "John",
                "content": "nested content",
            },
        }
        result = sanitize_attributes(attrs)
        assert result["document_id"] == "doc_1"
        assert "text" not in result["metadata"]
        assert "content" not in result["metadata"]
        assert result["metadata"]["author"] == "John"

    def test_list_sanitization(self):
        attrs = {
            "pages": [
                {"page_num": 1, "text": "page 1 text"},
                {"page_num": 2, "content": "page 2 content"},
            ]
        }
        result = sanitize_attributes(attrs)
        assert len(result["pages"]) == 2
        assert "text" not in result["pages"][0]
        assert "content" not in result["pages"][1]
        assert result["pages"][0]["page_num"] == 1
        assert result["pages"][1]["page_num"] == 2

    def test_does_not_mutate_input(self):
        attrs = {"document_id": "doc_1", "text": "sensitive"}
        original = attrs.copy()
        sanitize_attributes(attrs)
        assert attrs == original

    def test_empty_dict(self):
        assert sanitize_attributes({}) == {}

    def test_preserves_non_matching_keys(self):
        attrs = {
            "document_id": "doc_1",
            "page_count": 10,
            "processing_time_ms": 123.45,
            "status": "completed",
        }
        result = sanitize_attributes(attrs)
        assert result == attrs


class TestSetupTracingNoEndpoint:
    """setup_tracing without a usable endpoint is a strict no-op."""

    def test_returns_false_without_endpoint(self):
        assert setup_tracing("opendoc-ai") is False

    def test_returns_false_with_empty_endpoint(self):
        assert setup_tracing("opendoc-ai", endpoint="") is False

    def test_returns_false_with_none_endpoint(self):
        assert setup_tracing("opendoc-ai", endpoint=None) is False

    def test_no_endpoint_does_not_touch_tracer_provider(self, monkeypatch):
        """With no endpoint nothing is configured (no side effects)."""
        from opendoc_ai.observability import otel_setup

        called: list[object] = []

        def _fail_if_called(*args, **kwargs):  # pragma: no cover - must not run
            called.append(args)
            raise AssertionError("tracer provider must not be configured")

        monkeypatch.setattr(
            otel_setup, "_configure_otlp", _fail_if_called, raising=True
        )
        assert setup_tracing("opendoc-ai") is False
        assert setup_tracing("opendoc-ai", endpoint="   ") is False
        assert called == []


def test_setup_tracing_with_endpoint_requires_sdk():
    """With an endpoint but no SDK installed, setup_tracing is a no-op."""
    if OTEL_SDK_AVAILABLE:
        pytest.skip("OpenTelemetry SDK installed; covered by installed-path tests")
    assert setup_tracing("opendoc-ai", endpoint="http://localhost:4318/v1/traces") is False


class TestSetupTracingInstalledPath:
    """Installed-path tests: skip unless the full OTLP stack is present."""

    def test_setup_tracing_with_endpoint_returns_true(self):
        pytest.importorskip("opentelemetry.sdk")
        pytest.importorskip("opentelemetry.exporter.otlp.proto.trace_exporter")
        if not OTEL_SDK_AVAILABLE:
            pytest.skip("OpenTelemetry SDK/exporter not importable in this env")
        result = setup_tracing(
            "opendoc-ai", endpoint="http://localhost:4318/v1/traces"
        )
        assert result is True

    def test_setup_tracing_registers_tracer_provider(self):
        pytest.importorskip("opentelemetry.sdk")
        if not OTEL_SDK_AVAILABLE:
            pytest.skip("OpenTelemetry SDK not importable in this env")
        from opentelemetry import trace

        setup_tracing("test-service", endpoint="http://localhost:4318")
        tracer = trace.get_tracer("test")
        assert tracer is not None


class TestInstrumentFastAPI:
    """instrument_fastapi is guarded: False when unavailable, never raises."""

    def test_returns_false_when_instrumentation_not_installed(self):
        from opendoc_ai.observability.otel_setup import _FastAPIInstrumentor

        if _FastAPIInstrumentor is not None:
            pytest.skip("FastAPI instrumentation installed; covered below")
        assert instrument_fastapi(object()) is False

    def test_does_not_raise_on_garbage_app(self):
        from opendoc_ai.observability.otel_setup import _FastAPIInstrumentor

        if _FastAPIInstrumentor is not None:
            pytest.skip("FastAPI instrumentation installed")
        assert instrument_fastapi(None) is False

    def test_installed_path_instruments_fastapi_app(self):
        pytest.importorskip("opentelemetry.instrumentation.fastapi")
        pytest.importorskip("fastapi")
        from opendoc_ai.observability.otel_setup import _FastAPIInstrumentor

        if _FastAPIInstrumentor is None:
            pytest.skip("instrumentation not importable in this env")

        from fastapi import FastAPI

        app = FastAPI()

        @app.get("/ping")
        def ping() -> dict[str, str]:
            return {"pong": "ok"}

        assert instrument_fastapi(app) is True


def _module_present(name: str) -> bool:
    """find_spec raises ModuleNotFoundError when a parent package is missing."""
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def test_availability_flag_reflects_install_state():
    """OTEL_SDK_AVAILABLE must agree with a live import probe."""
    sdk_present = _module_present("opentelemetry.sdk")
    exporter_present = _module_present(
        "opentelemetry.exporter.otlp.proto.trace_exporter"
    )
    assert OTEL_SDK_AVAILABLE is (sdk_present and exporter_present)
