"""Ensure packages/contracts/openapi.yaml covers every FastAPI route.

Compares the hand-written contract against ``app.openapi()`` so new endpoints
cannot ship without a spec entry (and vice versa).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

SPEC_PATH = Path(__file__).resolve().parents[1] / "packages" / "contracts" / "openapi.yaml"

HTTP_METHODS = ("get", "post", "put", "delete", "patch", "head", "options")


@pytest.fixture(scope="module")
def spec() -> dict:
    assert SPEC_PATH.is_file(), f"missing OpenAPI contract: {SPEC_PATH}"
    with SPEC_PATH.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    assert isinstance(data, dict), "openapi.yaml must parse to a mapping"
    return data


@pytest.fixture(scope="module")
def app_spec() -> dict:
    from opendoc_ai.api.app import app

    return app.openapi()


def _methods(operation_map: dict) -> set[str]:
    return {m for m in operation_map if m in HTTP_METHODS}


def test_yaml_parses_and_declares_openapi(spec: dict) -> None:
    assert str(spec.get("openapi", "")).startswith("3."), "expected OpenAPI 3.x"
    assert "paths" in spec and isinstance(spec["paths"], dict)
    assert "components" in spec


def test_every_app_path_is_documented(spec: dict, app_spec: dict) -> None:
    app_paths = set(app_spec["paths"])
    yaml_paths = set(spec["paths"])
    missing = sorted(app_paths - yaml_paths)
    assert not missing, f"routes missing from openapi.yaml: {missing}"


def test_no_stale_paths_in_yaml(spec: dict, app_spec: dict) -> None:
    app_paths = set(app_spec["paths"])
    yaml_paths = set(spec["paths"])
    extra = sorted(yaml_paths - app_paths)
    assert not extra, f"stale paths in openapi.yaml not present on app: {extra}"


def test_methods_match_per_path(spec: dict, app_spec: dict) -> None:
    mismatches: list[str] = []
    for path in sorted(set(spec["paths"]) & set(app_spec["paths"])):
        yaml_ops = _methods(spec["paths"][path])
        app_ops = _methods(app_spec["paths"][path])
        if yaml_ops != app_ops:
            mismatches.append(f"{path}: yaml={sorted(yaml_ops)} app={sorted(app_ops)}")
    assert not mismatches, "method mismatches:\n" + "\n".join(mismatches)


def test_assignment_routes_present(spec: dict) -> None:
    """Spot-check the routes called out in the contracts assignment."""
    required = {
        "/api/v1/documents/{document_id}": {"delete"},
        "/api/v1/documents/{document_id}/runs": {"get"},
        "/api/v1/runs/{run_id}/pages/{page_number}": {"get"},
        "/api/v1/runs/{run_id}/events": {"get"},
        "/api/v1/documents/upload-session": {"post"},
        "/api/v1/uploads/{upload_id}": {"put"},
        "/api/v1/uploads/{upload_id}/complete": {"post"},
        "/metrics": {"get"},
    }
    for path, methods in required.items():
        assert path in spec["paths"], f"missing path {path}"
        ops = _methods(spec["paths"][path])
        assert methods <= ops, f"{path} missing methods {sorted(methods - ops)}"


def test_error_envelope_schema(spec: dict) -> None:
    schemas = spec.get("components", {}).get("schemas", {})
    assert "ErrorEnvelope" in schemas, "components.schemas.ErrorEnvelope is required"
    envelope = schemas["ErrorEnvelope"]
    assert set(envelope.get("required", [])) >= {"code", "message", "request_id", "details"}
    props = envelope.get("properties", {})
    assert {"code", "message", "request_id", "details"} <= set(props)


def test_sse_events_response_is_event_stream(spec: dict) -> None:
    op = spec["paths"]["/api/v1/runs/{run_id}/events"]["get"]
    content = op["responses"]["200"]["content"]
    assert "text/event-stream" in content


def test_metrics_response_is_prometheus_text(spec: dict) -> None:
    op = spec["paths"]["/metrics"]["get"]
    content = op["responses"]["200"]["content"]
    assert "text/plain" in content
