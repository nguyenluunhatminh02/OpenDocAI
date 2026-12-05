"""Audit records for result/export/delete must carry actor/workspace/action/time
and never document bytes or raw text (Master Plan §17.4).

The live API does not call the audit recorders yet (``AuditMiddleware`` is
imported by ``app.py`` but not defined in ``audit.py``), so these tests drive a
throwaway FastAPI app that wires the recorder helpers the way the integrator
should, and also call the helpers directly.  No DB table is required: the
current audit log is an in-memory list.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, Response
from starlette.testclient import TestClient

from opendoc_ai.api import audit

# Marker strings that must never appear in any audit record.  The first is
# representative raw document text; the second is representative binary bytes
# that a download/export response body would contain.
SECRET_TEXT = (
    "Công văn số 123/2024 — nội dung bí mật của hợp đồng mua bán tài sản "
    "của doanh nghiệp, bao gồm số tài khoản ngân hàng 0123456789 và "
    "thông tin cá nhân của giám đốc điều hành."
)
SECRET_BYTES = bytes(range(256)) * 4  # 1 KiB of non-text binary

# Any string field longer than this in an audit event is treated as content
# leakage (identifiers, roles, formats, hashes stay well under this).
_MAX_SAFE_FIELD_LEN = 80


@pytest.fixture(autouse=True)
def _clear_audit_log():
    audit.clear()
    yield
    audit.clear()


def _event_strings(event: audit.AuditEvent) -> list[str]:
    """Flatten every string-ish value stored on an audit event."""
    values: list[str] = []
    for name in (
        "workspace",
        "event_type",
        "role",
        "resource_type",
        "resource_id",
        "outcome",
    ):
        values.append(getattr(event, name))
    if event.principal is not None:
        values.append(event.principal)
    for key, value in event.details.items():
        values.append(str(key))
        values.append(str(value))
    return values


def _assert_no_content_leak(event: audit.AuditEvent) -> None:
    """Audit records hold short identifiers only — never payload bytes/text."""
    assert isinstance(event.timestamp, datetime)
    assert event.timestamp.tzinfo is not None, "timestamp must be timezone-aware"

    for value in _event_strings(event):
        assert len(value) <= _MAX_SAFE_FIELD_LEN, (
            f"audit field too long ({len(value)} chars) — looks like document content: "
            f"{value[:60]!r}..."
        )
        assert SECRET_TEXT[:40] not in value, "raw document text leaked into audit event"
        assert "\x00" not in value, "raw bytes leaked into audit event"

    # details must stay a flat dict of short scalars (e.g. export format).
    for key, value in event.details.items():
        assert isinstance(key, str) and len(key) <= _MAX_SAFE_FIELD_LEN
        assert isinstance(value, (str, int, float, bool)), (
            f"details[{key!r}] must be a short scalar, got {type(value).__name__}"
        )
        if isinstance(value, str):
            assert len(value) <= _MAX_SAFE_FIELD_LEN


def _build_throwaway_app() -> FastAPI:
    """Minimal stand-in for the three sensitive endpoints, wired to audit.

    Response bodies intentionally carry SECRET_TEXT / SECRET_BYTES so a leak
    into the audit log would fail the assertions above.
    """
    app = FastAPI()
    docs: dict[str, bytes] = {"doc_secret": SECRET_BYTES}
    runs: dict[str, dict] = {
        "run_secret": {
            "result": SECRET_TEXT.encode("utf-8"),
            "export_md": SECRET_TEXT.encode("utf-8"),
        }
    }

    @app.get("/api/v1/runs/{run_id}/result")
    def run_result(run_id: str, workspace: str = "ws_audit"):
        principal = "key_deadbeefcafe"
        role = "owner"
        if run_id not in runs:
            audit.record_download(
                workspace=workspace,
                role=role,
                document_id=run_id,  # resource_id is the run under review
                outcome="denied",
                principal=principal,
            )
            return Response(status_code=404, content=b'{"detail":"run_not_found"}')
        # Download of the run result: identifiers only in the audit trail.
        audit.record(
            workspace=workspace,
            event_type="download",
            role=role,
            resource_type="run",
            resource_id=run_id,
            outcome="success",
            principal=principal,
            details={"endpoint": "runs.result"},
        )
        return Response(content=runs[run_id]["result"], media_type="application/json")

    @app.get("/api/v1/runs/{run_id}/export")
    def run_export(run_id: str, format: str = "md", workspace: str = "ws_audit"):
        principal = "key_deadbeefcafe"
        role = "owner"
        if run_id not in runs:
            audit.record_export(
                workspace=workspace,
                role=role,
                run_id=run_id,
                format=format,
                outcome="denied",
                principal=principal,
            )
            return Response(status_code=404, content=b'{"detail":"run_not_found"}')
        audit.record_export(
            workspace=workspace,
            role=role,
            run_id=run_id,
            format=format,
            outcome="success",
            principal=principal,
        )
        return Response(content=runs[run_id]["export_md"], media_type="text/markdown")

    @app.delete("/api/v1/documents/{document_id}")
    def delete_document(document_id: str, workspace: str = "ws_audit"):
        principal = "key_deadbeefcafe"
        role = "owner"
        if document_id not in docs:
            audit.record_delete(
                workspace=workspace,
                role=role,
                document_id=document_id,
                outcome="denied",
                principal=principal,
            )
            return Response(status_code=404, content=b'{"detail":"document_not_found"}')
        # Soft-delete: record ids only, never the stored bytes.
        audit.record_delete(
            workspace=workspace,
            role=role,
            document_id=document_id,
            outcome="success",
            principal=principal,
        )
        del docs[document_id]
        return Response(
            content=f'{{"document_id":"{document_id}","status":"deleted"}}',
            media_type="application/json",
        )

    return app


@pytest.fixture()
def client():
    return TestClient(_build_throwaway_app())


class TestRunResultAudit:
    def test_result_download_recorded_with_actor_workspace_action_time(self, client):
        response = client.get("/api/v1/runs/run_secret/result")
        assert response.status_code == 200
        # Response body carries the secret; the audit trail must not.
        assert SECRET_TEXT.encode("utf-8") in response.content

        events = audit.query(event_type="download")
        assert len(events) == 1
        event = events[0]
        assert event.workspace == "ws_audit"
        assert event.event_type == "download"  # action
        assert event.principal == "key_deadbeefcafe"  # actor
        assert event.role == "owner"
        assert event.resource_type == "run"
        assert event.resource_id == "run_secret"
        assert event.outcome == "success"
        assert isinstance(event.timestamp, datetime)
        assert event.timestamp.tzinfo is not None
        _assert_no_content_leak(event)

    def test_result_miss_is_audited_denied_without_content(self, client):
        response = client.get("/api/v1/runs/run_missing/result")
        assert response.status_code == 404

        events = audit.query(event_type="download")
        assert len(events) == 1
        event = events[0]
        assert event.outcome == "denied"
        assert event.resource_id == "run_missing"
        assert event.principal is not None
        assert event.workspace == "ws_audit"
        _assert_no_content_leak(event)


class TestExportAudit:
    def test_export_recorded_with_format_details_and_no_text(self, client):
        response = client.get("/api/v1/runs/run_secret/export", params={"format": "md"})
        assert response.status_code == 200
        assert SECRET_TEXT.encode("utf-8") in response.content

        events = audit.query(event_type="export")
        assert len(events) == 1
        event = events[0]
        assert event.workspace == "ws_audit"
        assert event.event_type == "export"  # action
        assert event.principal == "key_deadbeefcafe"  # actor
        assert event.resource_type == "run"
        assert event.resource_id == "run_secret"
        assert event.outcome == "success"
        assert event.details.get("format") == "md"
        assert isinstance(event.timestamp, datetime)
        assert event.timestamp.tzinfo is not None
        _assert_no_content_leak(event)
        # The exported markdown body must not be stored in details either.
        assert all("Công văn" not in str(v) for v in event.details.values())

    def test_export_miss_audited_denied(self, client):
        response = client.get("/api/v1/runs/run_missing/export")
        assert response.status_code == 404

        events = audit.query(event_type="export")
        assert len(events) == 1
        event = events[0]
        assert event.outcome == "denied"
        assert event.resource_id == "run_missing"
        _assert_no_content_leak(event)


class TestDeleteDocumentAudit:
    def test_delete_recorded_without_document_bytes(self, client):
        response = client.delete("/api/v1/documents/doc_secret")
        assert response.status_code == 200

        events = audit.query(event_type="delete")
        assert len(events) == 1
        event = events[0]
        assert event.workspace == "ws_audit"
        assert event.event_type == "delete"  # action
        assert event.principal == "key_deadbeefcafe"  # actor
        assert event.resource_type == "document"
        assert event.resource_id == "doc_secret"
        assert event.outcome == "success"
        assert isinstance(event.timestamp, datetime)
        assert event.timestamp.tzinfo is not None
        _assert_no_content_leak(event)
        # Binary payload must never appear as a details value.
        for value in event.details.values():
            assert SECRET_BYTES[:32] not in str(value).encode("utf-8", "ignore")

    def test_delete_missing_document_audited_denied(self, client):
        response = client.delete("/api/v1/documents/doc_missing")
        assert response.status_code == 404

        events = audit.query(event_type="delete")
        assert len(events) == 1
        event = events[0]
        assert event.outcome == "denied"
        assert event.resource_id == "doc_missing"
        _assert_no_content_leak(event)


class TestRecorderHelpersDirectly:
    """Call the helpers directly (no HTTP) for the three sensitive actions."""

    def test_run_result_helper_shape(self):
        event = audit.record(
            workspace="ws_a",
            event_type="download",
            role="owner",
            resource_type="run",
            resource_id="run_1",
            outcome="success",
            principal="key_abc",
            details={"endpoint": "runs.result"},
        )
        assert event.workspace == "ws_a"
        assert event.event_type == "download"
        assert event.principal == "key_abc"
        assert isinstance(event.timestamp, datetime)
        _assert_no_content_leak(event)

    def test_export_helper_shape(self):
        event = audit.record_export(
            workspace="ws_a",
            role="owner",
            run_id="run_1",
            format="json",
            outcome="success",
            principal="key_abc",
        )
        assert event.event_type == "export"
        assert event.details == {"format": "json"}
        assert event.principal == "key_abc"
        _assert_no_content_leak(event)

    def test_delete_helper_shape(self):
        event = audit.record_delete(
            workspace="ws_a",
            role="owner",
            document_id="doc_1",
            outcome="success",
            principal="key_abc",
        )
        assert event.event_type == "delete"
        assert event.resource_id == "doc_1"
        _assert_no_content_leak(event)

    def test_helpers_denied_outcome_without_principal(self):
        event = audit.record_export(
            workspace="ws_a",
            role="viewer",
            run_id="run_2",
            format="md",
            outcome="denied",
        )
        _assert_no_content_leak(event)
        assert event.principal is None
        assert event.outcome == "denied"


class TestNoLongTextFieldsAnywhere:
    def test_all_recorded_events_have_only_short_fields(self, client):
        client.get("/api/v1/runs/run_secret/result")
        client.get("/api/v1/runs/run_secret/export")
        client.delete("/api/v1/documents/doc_secret")
        client.get("/api/v1/runs/run_missing/result")

        events = audit.query()
        assert len(events) >= 4
        for event in events:
            _assert_no_content_leak(event)
            # Explicit: no field may hold document bytes as a bytes object.
            for value in event.details.values():
                assert not isinstance(value, (bytes, bytearray, memoryview))

    def test_timestamps_are_utc_ordered_and_present(self, client):
        client.get("/api/v1/runs/run_secret/result")
        client.delete("/api/v1/documents/doc_secret")

        events = audit.query()
        assert len(events) == 2
        for event in events:
            assert event.timestamp.tzinfo is not None
            assert event.timestamp <= datetime.now(timezone.utc)
        # Both events recorded in this test share the same log; timestamps
        # must be non-decreasing in insertion order.
        assert events[0].timestamp <= events[1].timestamp


class TestQueryFiltersForSecurityReview:
    def test_filter_by_workspace_and_outcome(self, client):
        client.get("/api/v1/runs/run_secret/result")
        client.delete("/api/v1/documents/doc_missing")

        success = audit.query(workspace="ws_audit", outcome="success")
        denied = audit.query(workspace="ws_audit", outcome="denied")
        assert len(success) >= 1
        assert len(denied) >= 1
        for event in success + denied:
            _assert_no_content_leak(event)

    def test_clear_between_tests_does_not_leak_state(self):
        audit.record_delete("ws_x", "owner", "doc_x", "success", principal="k")
        assert len(audit.query()) == 1
        audit.clear()
        assert audit.query() == []
