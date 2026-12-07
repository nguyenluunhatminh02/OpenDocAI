"""Tests for the human feedback loop API (Phase 3.8).

Covers ``python/opendoc_ai/api/feedback_routes.py``:

- save + list roundtrip through ``field_corrections``
- authorization (``review:write`` to write, ``documents:read`` to read)
- unknown run → 404 envelope
- empty corrections → 422 envelope

The router is mounted on a standalone FastAPI app (never on the shared
``api.app`` singleton) so OpenAPI/route assertions elsewhere in the suite
are unaffected. The real exception handlers from ``api.app`` are reused so
the error envelope (``code``/``message``/``request_id``/``details``) is the
production one.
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
    return make_run(run_id="run_fb_001", doc_id="doc_fb_001", status="succeeded")


def _enable_auth(monkeypatch, keys: str) -> None:
    monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
    monkeypatch.setenv("OPENDOC_API_KEYS", keys)


def _feedback_url(run_id: str) -> str:
    return f"/api/v1/runs/{run_id}/feedback"


# ---------------------------------------------------------------------------
# Roundtrip
# ---------------------------------------------------------------------------


def test_save_and_list_roundtrip(client, run_id):
    resp = client.post(
        _feedback_url(run_id),
        json={
            "corrections": [
                {"field_name": "invoice_number", "old_value": "A-1", "new_value": "A-2"},
                {"field_name": "total_amount", "new_value": "1234.56"},
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["saved"] == 2
    assert len(body["ids"]) == 2
    assert all(isinstance(i, str) and i for i in body["ids"])

    listed = client.get(_feedback_url(run_id))
    assert listed.status_code == 200
    items = listed.json()["corrections"]
    assert len(items) == 2

    by_field = {c["field_name"]: c for c in items}
    assert set(by_field) == {"invoice_number", "total_amount"}

    inv = by_field["invoice_number"]
    assert inv["old_value"] == "A-1"
    assert inv["new_value"] == "A-2"
    assert inv["id"] == body["ids"][0]
    assert inv["created_at"]

    total = by_field["total_amount"]
    assert total["old_value"] is None
    assert total["new_value"] == "1234.56"
    assert total["id"] == body["ids"][1]


def test_list_empty_before_any_correction(client, run_id):
    resp = client.get(_feedback_url(run_id))
    assert resp.status_code == 200
    assert resp.json()["corrections"] == []


def test_saved_rows_use_run_workspace(client, run_id):
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import FieldCorrection
    from opendoc_ai.db.repository import ensure_workspace

    client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "vendor", "new_value": "ACME"}]},
    )

    with get_session() as session:
        ws = ensure_workspace(session)
        rows = session.query(FieldCorrection).filter(FieldCorrection.run_id == run_id).all()
        assert len(rows) == 1
        assert rows[0].workspace_id == ws.id
        assert rows[0].corrected_by is not None


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


def test_write_denied_without_review_write(client, run_id, monkeypatch):
    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = client.post(
        _feedback_url(run_id),
        headers={"X-API-Key": "viewer-key"},
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "FORBIDDEN"
    assert body["message"] == "insufficient_permissions"
    assert body["request_id"]

    # Nothing persisted.
    listed = client.get(_feedback_url(run_id), headers={"X-API-Key": "viewer-key"})
    assert listed.status_code == 200
    assert listed.json()["corrections"] == []


def test_write_allowed_for_reviewer(client, run_id, monkeypatch):
    _enable_auth(monkeypatch, "rev-key:default:reviewer")
    resp = client.post(
        _feedback_url(run_id),
        headers={"X-API-Key": "rev-key"},
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 200
    assert resp.json()["saved"] == 1


def test_read_requires_documents_read(client, run_id, monkeypatch):
    _enable_auth(monkeypatch, "anon-key:default:nowhere")
    resp = client.get(_feedback_url(run_id), headers={"X-API-Key": "anon-key"})
    # Unknown roles are rejected by resolve_workspace / check().
    assert resp.status_code in (401, 403)


def test_missing_api_key_when_auth_enabled(client, run_id, monkeypatch):
    _enable_auth(monkeypatch, "owner-key:default:owner")
    resp = client.get(_feedback_url(run_id))
    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHORIZED"


def test_cross_workspace_run_not_visible(client, monkeypatch, isolated_env):
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, "ws_other")
        session.add(
            Document(
                id="doc_other",
                workspace_id=ws.id,
                display_name="other.pdf",
                mime_type="application/pdf",
                file_size_bytes=1,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id="dv_other",
                document_id="doc_other",
                version_number=1,
                source_object_key="validated/ws_other/doc_other/dv_other/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id="run_other_ws",
                document_version_id="dv_other",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="succeeded",
            )
        )

    _enable_auth(monkeypatch, "owner-key:default:owner")
    headers = {"X-API-Key": "owner-key"}

    resp = client.post(
        _feedback_url("run_other_ws"),
        headers=headers,
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "RUN_NOT_FOUND"

    resp = client.get(_feedback_url("run_other_ws"), headers=headers)
    assert resp.status_code == 404
    assert resp.json()["code"] == "RUN_NOT_FOUND"


# ---------------------------------------------------------------------------
# Unknown run / validation
# ---------------------------------------------------------------------------


def test_unknown_run_post_404(client):
    resp = client.post(
        _feedback_url("run_does_not_exist"),
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "RUN_NOT_FOUND"
    assert body["message"] == "run_not_found"
    assert body["request_id"]
    assert "details" in body


def test_unknown_run_get_404(client):
    resp = client.get(_feedback_url("run_does_not_exist"))
    assert resp.status_code == 404
    assert resp.json()["code"] == "RUN_NOT_FOUND"


def test_empty_corrections_422(client, run_id):
    resp = client.post(_feedback_url(run_id), json={"corrections": []})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"]
    assert body["details"]["errors"]


def test_missing_corrections_key_422(client, run_id):
    resp = client.post(_feedback_url(run_id), json={})
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_correction_missing_new_value_422(client, run_id):
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "a"}]},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_correction_empty_field_name_422(client, run_id):
    resp = client.post(
        _feedback_url(run_id),
        json={"corrections": [{"field_name": "", "new_value": "b"}]},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Router contract (standalone module, not duplicated into app.py)
# ---------------------------------------------------------------------------


def test_router_declares_expected_paths():
    from opendoc_ai.api.feedback_routes import router

    paths = {route.path for route in router.routes}
    assert "/api/v1/runs/{run_id}/feedback" in paths
    methods = {
        (route.path, m) for route in router.routes for m in route.methods
    }
    assert ("/api/v1/runs/{run_id}/feedback", "POST") in methods
    assert ("/api/v1/runs/{run_id}/feedback", "GET") in methods


def test_router_does_not_duplicate_review_endpoint():
    from opendoc_ai.api.feedback_routes import router

    paths = {route.path for route in router.routes}
    assert not any(p.endswith("/review") for p in paths)
