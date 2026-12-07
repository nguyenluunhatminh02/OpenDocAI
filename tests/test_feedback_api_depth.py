"""Depth tests for the human feedback loop API (Phase 3.8).

Covers edge cases beyond ``tests/test_feedback_api.py``:

- Unicode/Vietnamese text in field_name, old_value, new_value
- Whitespace-only and boundary-length field_name values
- Field name length validation (255 max, 256 rejected)
- Non-string field_name (int) → 422
- Malformed JSON body → 422 VALIDATION_ERROR
- Empty body → 422
- Null corrections → 422
- String instead of list for corrections → 422
- Method not allowed (PUT) → 405
- Request ID propagation (custom X-Request-ID echoed in errors)
- Multiple corrections with duplicate field_names (no uniqueness constraint)
- Very large new_value (Text column)
- Ordering of corrections in list response (created_at ascending)
- Feature flag off path (feedback routes don't depend on OPENDOC_LLM_PROVIDER)
- Workspace isolation with multiple workspaces
- Auth role matrix (owner/reviewer can write, viewer cannot; all can read)
- Error envelope shape verification (code, message, request_id, details)
- Empty old_value vs None old_value
- Special characters in field_name
- Saved IDs uniqueness across multiple saves
- corrected_by field populated from principal_id
- created_at format (ISO)
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient


@pytest.fixture()
def client(isolated_env):
    from opendoc_ai.api import app as app_module
    from opendoc_ai.api.feedback_routes import router

    test_app = FastAPI()
    test_app.include_router(router)
    test_app.add_exception_handler(HTTPException, app_module.http_exception_handler)
    test_app.add_exception_handler(RequestValidationError, app_module.validation_exception_handler)

    from opendoc_ai.db import init_db

    init_db()

    with TestClient(test_app) as c:
        yield c


@pytest.fixture()
def run_id(make_run):
    return make_run(run_id="run_fb_depth_001", doc_id="doc_fb_depth_001", status="succeeded")


def _enable_auth(monkeypatch, keys: str) -> None:
    monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
    monkeypatch.setenv("OPENDOC_API_KEYS", keys)


def _feedback_url(run_id: str) -> str:
    return f"/api/v1/runs/{run_id}/feedback"


# ---------------------------------------------------------------------------
# Unicode / Vietnamese text
# ---------------------------------------------------------------------------


def test_unicode_vietnamese_field_name(client, run_id):
    """Vietnamese characters in field_name should be accepted."""
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {"field_name": "số_hóa_đơn", "old_value": "A-1", "new_value": "A-2"},
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["saved"] == 1

    listed = client.get(_feedback_url(run_id))
    assert listed.status_code == 200
    items = listed.json()["corrections"]
    assert len(items) == 1
    assert items[0]["field_name"] == "số_hóa_đơn"


def test_unicode_vietnamese_values(client, run_id):
    """Vietnamese text in old_value and new_value should be preserved."""
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {
                    "field_name": "vendor_name",
                    "old_value": "Công ty A",
                    "new_value": "Công ty TNHH B",
                },
            ]
        },
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["old_value"] == "Công ty A"
    assert items[0]["new_value"] == "Công ty TNHH B"


def test_unicode_emoji_and_special_chars(client, run_id):
    """Emoji and special characters in values should be preserved."""
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {
                    "field_name": "notes",
                    "new_value": "Invoice #123 🧾 — verified ✓",
                },
            ]
        },
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["new_value"] == "Invoice #123 🧾 — verified ✓"


# ---------------------------------------------------------------------------
# Field name boundary validation
# ---------------------------------------------------------------------------


def test_field_name_at_max_length_255(client, run_id):
    """Field name at exactly 255 characters should succeed."""
    long_name = "x" * 255
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": long_name, "new_value": "b"}]},
    )
    assert resp.status_code == 200
    assert resp.json()["saved"] == 1

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["field_name"] == long_name


def test_field_name_over_max_length_256(client, run_id):
    """Field name at 256 characters should be rejected with 422."""
    long_name = "x" * 256
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": long_name, "new_value": "b"}]},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"]
    assert body["details"]["errors"]


def test_whitespace_only_field_name(client, run_id):
    """Whitespace-only field_name passes pydantic min_length=1 (space is 1 char)."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": " ", "new_value": "b"}]},
    )
    # Whitespace-only passes validation (min_length counts chars, not stripped)
    assert resp.status_code == 200
    assert resp.json()["saved"] == 1


def test_non_string_field_name_int(client, run_id):
    """Integer field_name should be rejected with 422."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": 123, "new_value": "b"}]},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    errors = body["details"]["errors"]
    assert any("field_name" in str(e.get("loc")) for e in errors)


# ---------------------------------------------------------------------------
# Malformed request bodies
# ---------------------------------------------------------------------------


def test_malformed_json_body(client, run_id):
    """Malformed JSON should return 422 VALIDATION_ERROR."""
    resp = client.post(
        _feedback_url(run_id),
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["message"] == "request_validation_failed"
    assert body["request_id"]
    assert body["details"]["errors"]


def test_empty_body(client, run_id):
    """Empty body should return 422 VALIDATION_ERROR."""
    resp = client.post(
        _feedback_url(run_id),
        content=b"",
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"


def test_null_corrections(client, run_id):
    """Null corrections should return 422 VALIDATION_ERROR."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": None},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    errors = body["details"]["errors"]
    assert any("corrections" in str(e.get("loc")) for e in errors)


def test_string_instead_of_list_corrections(client, run_id):
    """String instead of list for corrections should return 422."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": "oops"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    errors = body["details"]["errors"]
    assert any("corrections" in str(e.get("loc")) for e in errors)


# ---------------------------------------------------------------------------
# HTTP method validation
# ---------------------------------------------------------------------------


def test_method_not_allowed_put(client, run_id):
    """PUT method should return 405 Method Not Allowed."""
    resp = client.put(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 405


def test_method_not_allowed_delete(client, run_id):
    """DELETE method should return 405 Method Not Allowed."""
    resp = client.delete(_feedback_url(run_id))
    assert resp.status_code == 405


# ---------------------------------------------------------------------------
# Request ID propagation
# ---------------------------------------------------------------------------


def test_request_id_echoed_in_404(client, run_id):
    """Custom X-Request-ID should be echoed in error responses."""
    custom_rid = "req_custom_abc123"
    resp = client.get(
        _feedback_url("run_does_not_exist"),
        headers={"X-Request-ID": custom_rid},
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["request_id"] == custom_rid


def test_request_id_echoed_in_422(client, run_id):
    """Custom X-Request-ID should be echoed in validation errors."""
    custom_rid = "req_validation_xyz"
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": []},
        headers={"X-Request-ID": custom_rid},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["request_id"] == custom_rid


def test_request_id_generated_when_absent(client, run_id):
    """When X-Request-ID is absent, a generated ID should be present."""
    resp = client.get(_feedback_url("run_does_not_exist"))
    assert resp.status_code == 404
    body = resp.json()
    assert body["request_id"]
    assert body["request_id"].startswith("req_")


# ---------------------------------------------------------------------------
# Multiple corrections and duplicate field names
# ---------------------------------------------------------------------------


def test_multiple_corrections_duplicate_field_names(client, run_id):
    """Multiple corrections with the same field_name should all be saved."""
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {"field_name": "vendor", "new_value": "ACME v1"},
                {"field_name": "vendor", "new_value": "ACME v2"},
                {"field_name": "vendor", "new_value": "ACME v3"},
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["saved"] == 3
    assert len(body["ids"]) == 3
    # All IDs should be unique
    assert len(set(body["ids"])) == 3

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert len(items) == 3
    assert all(item["field_name"] == "vendor" for item in items)


def test_saved_ids_unique_across_multiple_saves(client, run_id):
    """IDs from separate save calls should all be unique."""
    resp1 = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "1"}]},
    )
    resp2 = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "b", "new_value": "2"}]},
    )
    assert resp1.status_code == 200
    assert resp2.status_code == 200

    ids1 = resp1.json()["ids"]
    ids2 = resp2.json()["ids"]
    assert len(set(ids1 + ids2)) == len(ids1) + len(ids2)


# ---------------------------------------------------------------------------
# Large values and special characters
# ---------------------------------------------------------------------------


def test_very_large_new_value(client, run_id):
    """Very large new_value (10KB) should be accepted (Text column)."""
    large_value = "x" * 10_000
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "notes", "new_value": large_value}]},
    )
    assert resp.status_code == 200
    assert resp.json()["saved"] == 1

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["new_value"] == large_value


def test_special_characters_in_field_name(client, run_id):
    """Special characters (dots, dashes, underscores) in field_name should work."""
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {"field_name": "invoice.number-v2", "new_value": "A-1"},
                {"field_name": "total_amount_usd", "new_value": "1234.56"},
            ]
        },
    )
    assert resp.status_code == 200
    assert resp.json()["saved"] == 2

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    field_names = {item["field_name"] for item in items}
    assert field_names == {"invoice.number-v2", "total_amount_usd"}


# ---------------------------------------------------------------------------
# Ordering and timestamps
# ---------------------------------------------------------------------------


def test_corrections_ordered_by_created_at(client, run_id):
    """List response should order corrections by created_at ascending."""
    import time

    # Save first batch
    resp1 = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "first", "new_value": "1"}]},
    )
    assert resp1.status_code == 200

    # Small delay to ensure different timestamps
    time.sleep(0.01)

    # Save second batch
    resp2 = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "second", "new_value": "2"}]},
    )
    assert resp2.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert len(items) == 2
    # First item should be "first", second should be "second"
    assert items[0]["field_name"] == "first"
    assert items[1]["field_name"] == "second"


def test_created_at_iso_format(client, run_id):
    """created_at should be in ISO format."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    created_at = items[0]["created_at"]
    # ISO format should contain 'T' separator
    assert "T" in created_at
    # Should be parseable (basic check)
    assert len(created_at) > 10


# ---------------------------------------------------------------------------
# Feature flag off path
# ---------------------------------------------------------------------------


def test_feedback_routes_independent_of_llm_provider(client, run_id, monkeypatch):
    """Feedback routes should work regardless of OPENDOC_LLM_PROVIDER setting."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200
    assert resp.json()["saved"] == 1


# ---------------------------------------------------------------------------
# Workspace isolation (multi-workspace)
# ---------------------------------------------------------------------------


def test_workspace_isolation_multiple_workspaces(client, monkeypatch, isolated_env):
    """Corrections from workspace A should not be visible in workspace B."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()

    # Create runs in two different workspaces
    with get_session() as session:
        ws1 = ensure_workspace(session, "ws_alpha")
        ws2 = ensure_workspace(session, "ws_beta")

        # Run in ws_alpha
        session.add(
            Document(
                id="doc_alpha",
                workspace_id=ws1.id,
                display_name="alpha.pdf",
                mime_type="application/pdf",
                file_size_bytes=1,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id="dv_alpha",
                document_id="doc_alpha",
                version_number=1,
                source_object_key="validated/ws_alpha/doc_alpha/dv_alpha/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id="run_alpha",
                document_version_id="dv_alpha",
                workspace_id=ws1.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="succeeded",
            )
        )

        # Run in ws_beta
        session.add(
            Document(
                id="doc_beta",
                workspace_id=ws2.id,
                display_name="beta.pdf",
                mime_type="application/pdf",
                file_size_bytes=1,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id="dv_beta",
                document_id="doc_beta",
                version_number=1,
                source_object_key="validated/ws_beta/doc_beta/dv_beta/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id="run_beta",
                document_version_id="dv_beta",
                workspace_id=ws2.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="succeeded",
            )
        )

    # Configure auth: owner of ws_alpha
    _enable_auth(monkeypatch, "alpha-key:ws_alpha:owner,beta-key:ws_beta:owner")

    # Save correction in ws_alpha
    resp_alpha = client.post(
        _feedback_url("run_alpha"),
        headers={"X-API-Key": "alpha-key"},
        json={"corrections": [{"field_name": "vendor", "new_value": "ACME Alpha"}]},
    )
    assert resp_alpha.status_code == 200
    assert resp_alpha.json()["saved"] == 1

    # Try to access run_alpha from ws_beta context — should 404
    resp_beta_access_alpha = client.get(
        _feedback_url("run_alpha"),
        headers={"X-API-Key": "beta-key"},
    )
    assert resp_beta_access_alpha.status_code == 404
    assert resp_beta_access_alpha.json()["code"] == "RUN_NOT_FOUND"

    # Save correction in ws_beta
    resp_beta = client.post(
        _feedback_url("run_beta"),
        headers={"X-API-Key": "beta-key"},
        json={"corrections": [{"field_name": "vendor", "new_value": "ACME Beta"}]},
    )
    assert resp_beta.status_code == 200

    # List from ws_alpha should only see ws_alpha corrections
    listed_alpha = client.get(
        _feedback_url("run_alpha"),
        headers={"X-API-Key": "alpha-key"},
    )
    assert listed_alpha.status_code == 200
    items_alpha = listed_alpha.json()["corrections"]
    assert len(items_alpha) == 1
    assert items_alpha[0]["new_value"] == "ACME Alpha"

    # List from ws_beta should only see ws_beta corrections
    listed_beta = client.get(
        _feedback_url("run_beta"),
        headers={"X-API-Key": "beta-key"},
    )
    assert listed_beta.status_code == 200
    items_beta = listed_beta.json()["corrections"]
    assert len(items_beta) == 1
    assert items_beta[0]["new_value"] == "ACME Beta"


# ---------------------------------------------------------------------------
# Authorization role matrix
# ---------------------------------------------------------------------------


def test_owner_can_write_and_read(client, run_id, monkeypatch):
    """Owner role should have both review:write and documents:read."""
    _enable_auth(monkeypatch, "owner-key:default:owner")
    headers = {"X-API-Key": "owner-key"}

    resp_write = client.post(
        _feedback_url(run_id),
        headers=headers,
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp_write.status_code == 200

    resp_read = client.get(_feedback_url(run_id), headers=headers)
    assert resp_read.status_code == 200
    assert len(resp_read.json()["corrections"]) == 1


def test_reviewer_can_read(client, run_id, monkeypatch):
    """Reviewer role has documents:read (first pass only covered reviewer write)."""
    # Seed one correction locally (auth disabled), then read as reviewer.
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200

    _enable_auth(monkeypatch, "reviewer-key:default:reviewer")
    resp_read = client.get(_feedback_url(run_id), headers={"X-API-Key": "reviewer-key"})
    assert resp_read.status_code == 200
    items = resp_read.json()["corrections"]
    assert len(items) == 1
    assert items[0]["new_value"] == "b"


# ---------------------------------------------------------------------------
# Error envelope shape (structural: exact key set + types, not value re-checks)
# ---------------------------------------------------------------------------


def _assert_envelope_shape(body):
    """Envelope must be exactly code/message/request_id/details with proper types."""
    assert set(body.keys()) == {"code", "message", "request_id", "details"}
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["details"], dict)


def test_error_envelope_shape_404(client, run_id):
    """404 envelope has exactly the four production keys with correct types."""
    resp = client.get(_feedback_url("run_does_not_exist"))
    assert resp.status_code == 404
    _assert_envelope_shape(resp.json())


def test_error_envelope_shape_422(client, run_id):
    """422 envelope has exactly the four production keys; details.errors is a list."""
    resp = client.post(_feedback_url(run_id), json={"corrections": []})
    assert resp.status_code == 422
    body = resp.json()
    _assert_envelope_shape(body)
    assert "errors" in body["details"]
    assert isinstance(body["details"]["errors"], list)


def test_error_envelope_shape_403(client, run_id, monkeypatch):
    """403 envelope has exactly the four production keys with correct types."""
    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = client.post(
        _feedback_url(run_id),
        headers={"X-API-Key": "viewer-key"},
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 403
    _assert_envelope_shape(resp.json())


# ---------------------------------------------------------------------------
# Empty vs None old_value
# ---------------------------------------------------------------------------


def test_empty_string_old_value(client, run_id):
    """Empty string old_value should be accepted."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "old_value": "", "new_value": "b"}]},
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["old_value"] == ""


def test_none_old_value(client, run_id):
    """Explicit null old_value should be accepted and stored as null."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "old_value": None, "new_value": "b"}]},
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["old_value"] is None


# ---------------------------------------------------------------------------
# corrected_by field
# ---------------------------------------------------------------------------


def test_corrected_by_populated_from_principal(client, run_id, monkeypatch):
    """corrected_by should be populated from principal_id when auth is enabled."""
    _enable_auth(monkeypatch, "test-key:default:owner")
    headers = {"X-API-Key": "test-key"}

    resp = client.post(
        _feedback_url(run_id),
        headers=headers,
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id), headers=headers)
    items = listed.json()["corrections"]
    assert items[0]["corrected_by"] is not None
    # principal_id for API key is "key_" + sha256 hash prefix
    assert items[0]["corrected_by"].startswith("key_")


def test_corrected_by_local_principal(client, run_id):
    """corrected_by should be populated from local principal when auth is disabled."""
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200

    listed = client.get(_feedback_url(run_id))
    items = listed.json()["corrections"]
    assert items[0]["corrected_by"] is not None
    # local principal is "local:<workspace>:<role>"
    assert items[0]["corrected_by"].startswith("local:")


