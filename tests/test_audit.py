"""Tests for audit event logging (Master Plan §17.4)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException, Request
from starlette.testclient import TestClient

from opendoc_ai.api import audit
from opendoc_ai.api.authz import check, require_workspace, resolve_workspace


@pytest.fixture(autouse=True)
def _clear_audit_log():
    audit.clear()
    yield
    audit.clear()


class TestRecordDownload:
    def test_records_download_event(self):
        event = audit.record_download(
            workspace="ws_a",
            role="owner",
            document_id="doc_123",
            outcome="success",
            principal="key_1",
        )
        assert event.event_type == "download"
        assert event.workspace == "ws_a"
        assert event.role == "owner"
        assert event.resource_type == "document"
        assert event.resource_id == "doc_123"
        assert event.outcome == "success"
        assert event.principal == "key_1"
        assert event.timestamp is not None

    def test_download_without_principal(self):
        event = audit.record_download(
            workspace="ws_a",
            role="viewer",
            document_id="doc_456",
            outcome="success",
        )
        assert event.principal is None


class TestRecordExport:
    def test_records_export_event(self):
        event = audit.record_export(
            workspace="ws_b",
            role="reviewer",
            run_id="run_789",
            format="md",
            outcome="success",
            principal="key_2",
        )
        assert event.event_type == "export"
        assert event.workspace == "ws_b"
        assert event.role == "reviewer"
        assert event.resource_type == "run"
        assert event.resource_id == "run_789"
        assert event.outcome == "success"
        assert event.details == {"format": "md"}

    def test_export_json_format(self):
        event = audit.record_export(
            workspace="ws_a",
            role="owner",
            run_id="run_001",
            format="json",
            outcome="success",
        )
        assert event.details["format"] == "json"


class TestRecordDelete:
    def test_records_delete_event(self):
        event = audit.record_delete(
            workspace="ws_a",
            role="owner",
            document_id="doc_del",
            outcome="success",
            principal="key_owner",
        )
        assert event.event_type == "delete"
        assert event.workspace == "ws_a"
        assert event.role == "owner"
        assert event.resource_type == "document"
        assert event.resource_id == "doc_del"
        assert event.outcome == "success"

    def test_delete_denied_outcome(self):
        event = audit.record_delete(
            workspace="ws_a",
            role="viewer",
            document_id="doc_x",
            outcome="denied",
        )
        assert event.outcome == "denied"


class TestRecordReview:
    def test_records_review_event(self):
        event = audit.record_review(
            workspace="ws_c",
            role="reviewer",
            run_id="run_rev",
            outcome="success",
            principal="key_rev",
        )
        assert event.event_type == "review"
        assert event.workspace == "ws_c"
        assert event.role == "reviewer"
        assert event.resource_type == "run"
        assert event.resource_id == "run_rev"
        assert event.outcome == "success"


class TestQuery:
    def test_query_by_workspace(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_download("ws_b", "owner", "doc_2", "success")
        audit.record_download("ws_a", "viewer", "doc_3", "success")

        results = audit.query(workspace="ws_a")
        assert len(results) == 2
        assert all(e.workspace == "ws_a" for e in results)

    def test_query_by_event_type(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_export("ws_a", "owner", "run_1", "md", "success")
        audit.record_delete("ws_a", "owner", "doc_2", "success")

        results = audit.query(event_type="export")
        assert len(results) == 1
        assert results[0].event_type == "export"

    def test_query_by_principal(self):
        audit.record_download("ws_a", "owner", "doc_1", "success", principal="key_1")
        audit.record_download("ws_a", "reviewer", "doc_2", "success", principal="key_2")

        results = audit.query(principal="key_1")
        assert len(results) == 1
        assert results[0].principal == "key_1"

    def test_query_by_outcome(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_download("ws_a", "viewer", "doc_2", "denied")

        results = audit.query(outcome="denied")
        assert len(results) == 1
        assert results[0].outcome == "denied"

    def test_query_combined_filters(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_download("ws_a", "viewer", "doc_2", "denied")
        audit.record_download("ws_b", "owner", "doc_3", "success")

        results = audit.query(workspace="ws_a", outcome="success")
        assert len(results) == 1
        assert results[0].workspace == "ws_a"
        assert results[0].outcome == "success"

    def test_query_no_filters_returns_all(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_export("ws_b", "reviewer", "run_1", "md", "success")

        results = audit.query()
        assert len(results) == 2

    def test_query_empty_log(self):
        results = audit.query(workspace="ws_nonexistent")
        assert results == []


class TestClear:
    def test_clear_removes_all_events(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_export("ws_a", "owner", "run_1", "md", "success")
        assert len(audit.query()) == 2

        audit.clear()
        assert len(audit.query()) == 0


class TestAuditCorrectness:
    def test_viewer_download_logged(self):
        audit.record_download("ws_a", "viewer", "doc_1", "success")
        events = audit.query(event_type="download", role="viewer")
        assert len(events) == 1
        assert events[0].role == "viewer"

    def test_cross_tenant_events_isolated(self):
        audit.record_download("ws_a", "owner", "doc_1", "success")
        audit.record_download("ws_b", "owner", "doc_2", "success")

        events_a = audit.query(workspace="ws_a")
        events_b = audit.query(workspace="ws_b")

        assert len(events_a) == 1
        assert len(events_b) == 1
        assert events_a[0].resource_id == "doc_1"
        assert events_b[0].resource_id == "doc_2"

    def test_all_event_types_recorded(self):
        audit.record_download("ws", "owner", "doc_1", "success")
        audit.record_export("ws", "owner", "run_1", "md", "success")
        audit.record_delete("ws", "owner", "doc_2", "success")
        audit.record_review("ws", "reviewer", "run_2", "success")

        all_events = audit.query()
        types = {e.event_type for e in all_events}
        assert types == {"download", "export", "delete", "review"}


class TestAuthzAuditIntegration:
    def _build_app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/artifacts/{artifact_id}")
        def get_artifact(artifact_id: str, request: Request):
            p = resolve_workspace(request)
            if not check(p.role, "artifacts:read"):
                audit.record_download(p.workspace, p.role, artifact_id, "denied", principal=p.principal_id)
                raise HTTPException(status_code=403, detail="insufficient_permissions")
            audit.record_download(p.workspace, p.role, artifact_id, "success", principal=p.principal_id)
            return {"artifact_id": artifact_id}

        @app.get("/ws_a/documents/{document_id}")
        def get_ws_a_document(document_id: str, request: Request):
            p = resolve_workspace(request)
            try:
                require_workspace(p, "ws_a")
            except HTTPException:
                audit.record_download(p.workspace, p.role, document_id, "denied", principal=p.principal_id)
                raise
            audit.record_download(p.workspace, p.role, document_id, "success", principal=p.principal_id)
            return {"document_id": document_id}

        return app

    def test_download_success_and_denied_audited(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "owner-key:ws_a:owner,viewer-key:ws_a:viewer")
        client = TestClient(self._build_app())

        ok = client.get("/artifacts/art_1", headers={"X-API-Key": "owner-key"})
        assert ok.status_code == 200
        denied = client.get("/artifacts/art_1", headers={"X-API-Key": "viewer-key"})
        assert denied.status_code == 403

        events = audit.query(workspace="ws_a", event_type="download")
        assert len(events) == 2
        assert {e.outcome for e in events} == {"success", "denied"}
        assert {e.role for e in events} == {"owner", "viewer"}
        for e in events:
            assert e.principal is not None
            assert "owner-key" not in e.principal
            assert "viewer-key" not in e.principal

    def test_cross_tenant_denied_audited(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:owner")
        client = TestClient(self._build_app())

        ok = client.get("/ws_a/documents/doc_1", headers={"X-API-Key": "key_a"})
        assert ok.status_code == 200
        denied = client.get("/ws_a/documents/doc_1", headers={"X-API-Key": "key_b"})
        assert denied.status_code == 403

        assert len(audit.query(workspace="ws_a", outcome="success")) == 1
        denied_events = audit.query(workspace="ws_b", outcome="denied")
        assert len(denied_events) == 1
        assert denied_events[0].resource_id == "doc_1"
        assert audit.query(workspace="ws_b", outcome="success") == []
