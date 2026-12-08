"""Security regression tests for P1-authz fix.

These tests verify that routes use principal.workspace (from the API key
registry binding) instead of the client-supplied X-Workspace header when
a multi-key registry is configured.

Single-key mode: when only OPENDOC_API_KEY is set (OPENDOC_API_KEYS empty/
unset), that key is accepted and X-Workspace scopes the request. When
OPENDOC_API_KEYS is non-empty, every key must appear in the registry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from opendoc_ai.api.authz import resolve_workspace


_FIXTURES = Path(__file__).parent / "fixtures"


def _make_request(headers: dict | None = None):
    """Build a minimal Request object for testing resolve_workspace."""
    from fastapi import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/test",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# resolve_workspace() — single-key mode vs multi-key registry enforcement
# ---------------------------------------------------------------------------


class TestSingleKeyAndRegistryEnforcement:
    """Single-key mode accepts OPENDOC_API_KEY alone; a non-empty registry is
    still enforced (global key must appear in it when the registry is set)."""

    def test_single_key_without_registry_accepted_at_resolve(self, monkeypatch):
        """OPENDOC_API_KEY alone is accepted; X-Workspace is IGNORED (fixed
        server-side workspace) so a spoofed header cannot change tenant scope."""
        monkeypatch.setenv("OPENDOC_API_KEY", "global-secret")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)

        req = _make_request({"X-API-Key": "global-secret", "X-Workspace": "tenant-x"})

        principal = resolve_workspace(req)

        assert principal.workspace == "default"
        assert principal.role == "owner"
        assert principal.api_key == "global-secret"

    def test_single_key_with_empty_registry_accepted(self, monkeypatch):
        """Empty OPENDOC_API_KEYS behaves like unset: single-key mode with
        fixed workspace binding (X-Workspace still ignored)."""
        monkeypatch.setenv("OPENDOC_API_KEY", "global-secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "")

        req = _make_request({"X-API-Key": "global-secret", "X-Workspace": "any-tenant"})

        principal = resolve_workspace(req)

        assert principal.workspace == "default"
        assert principal.role == "owner"

    def test_global_key_not_in_nonempty_registry_rejected(self, monkeypatch):
        """When OPENDOC_API_KEYS is non-empty, the global key must appear in it."""
        monkeypatch.setenv("OPENDOC_API_KEY", "global-secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "other-key:ws_other:owner")

        req = _make_request({"X-API-Key": "global-secret", "X-Workspace": "tenant-x"})

        with pytest.raises(HTTPException) as exc_info:
            resolve_workspace(req)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "invalid_api_key"

    def test_wrong_key_rejected_without_registry(self, monkeypatch):
        """Wrong key is still 401 in single-key mode."""
        monkeypatch.setenv("OPENDOC_API_KEY", "global-secret")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)

        req = _make_request({"X-API-Key": "wrong", "X-Workspace": "tenant-x"})

        with pytest.raises(HTTPException) as exc_info:
            resolve_workspace(req)

        assert exc_info.value.status_code == 401

    def test_global_key_in_registry_accepted(self, monkeypatch):
        """Global key present in registry must be accepted with registry binding."""
        monkeypatch.setenv("OPENDOC_API_KEY", "global-secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "global-secret:ws_bound:owner")

        req = _make_request({"X-API-Key": "global-secret", "X-Workspace": "ws_ignored"})

        principal = resolve_workspace(req)

        # Registry binding wins, X-Workspace header is ignored
        assert principal.workspace == "ws_bound"
        assert principal.role == "owner"


# ---------------------------------------------------------------------------
# Route-level security: routes must use principal.workspace, not X-Workspace
# ---------------------------------------------------------------------------


class TestRoutesUsePrincipalWorkspace:
    """Integration tests against the real app to verify routes use principal.workspace.

    OLD (insecure) behavior: routes read workspace from X-Workspace header
    NEW (secure) behavior: routes read workspace from principal (key registry)

    If the fix is reverted, these tests FAIL because:
    - Documents uploaded to ws_a would be visible when querying ws_b with spoofed header
    - Cross-tenant isolation would break
    """

    @pytest.fixture()
    def auth_client(self, app_client, monkeypatch):
        """Client with auth enabled and two keys bound to different workspaces."""
        monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
        monkeypatch.setenv(
            "OPENDOC_API_KEYS",
            "key_ws_a:ws_a:owner,key_ws_b:ws_b:viewer",
        )
        return app_client

    def test_single_key_without_registry_allowed_at_route(self, auth_client, monkeypatch):
        """Empty registry → single-key mode: global key accepted (no 401)."""
        monkeypatch.setenv("OPENDOC_API_KEYS", "")

        resp = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "main-key", "X-Workspace": "any-tenant"},
        )

        assert resp.status_code == 200

    def test_routes_ignore_spoofed_workspace_header(self, auth_client):
        """Upload to ws_a, then query with key_ws_b + spoofed X-Workspace: ws_a.

        The listing must NOT see the document because key_ws_b is bound to ws_b,
        regardless of the X-Workspace header value.

        If reverted: the route would read workspace from X-Workspace header,
        making the document visible (cross-tenant leak).
        """
        # Upload as key_ws_a (bound to ws_a)
        data = (_FIXTURES / "simple.pdf").read_bytes()
        upload_resp = auth_client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-API-Key": "key_ws_a", "X-Workspace": "ws_a"},
        )
        assert upload_resp.status_code == 202
        doc_id = upload_resp.json()["document_id"]

        # Query as key_ws_b (bound to ws_b) with spoofed X-Workspace: ws_a
        # The listing must NOT see the document
        listing_resp = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "key_ws_b", "X-Workspace": "ws_a"},
        )
        assert listing_resp.status_code == 200

        listed_ids = [item["document_id"] for item in listing_resp.json()["items"]]
        assert doc_id not in listed_ids, (
            "Cross-tenant leak: document from ws_a visible to key_ws_b "
            "when X-Workspace header is spoofed"
        )

    def test_routes_use_principal_workspace_for_isolation(self, auth_client):
        """Upload to ws_a, verify it's visible to key_ws_a but not key_ws_b.

        If reverted: both keys would see the document when using X-Workspace: ws_a.
        """
        # Upload as key_ws_a
        data = (_FIXTURES / "simple.pdf").read_bytes()
        upload_resp = auth_client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-API-Key": "key_ws_a"},
        )
        assert upload_resp.status_code == 202
        doc_id = upload_resp.json()["document_id"]

        # key_ws_a (ws_a) can see it
        listing_a = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "key_ws_a"},
        )
        assert listing_a.status_code == 200
        ids_a = [item["document_id"] for item in listing_a.json()["items"]]
        assert doc_id in ids_a

        # key_ws_b (ws_b) cannot see it, even with spoofed header
        listing_b = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "key_ws_b", "X-Workspace": "ws_a"},
        )
        assert listing_b.status_code == 200
        ids_b = [item["document_id"] for item in listing_b.json()["items"]]
        assert doc_id not in ids_b

    def test_document_detail_uses_principal_workspace(self, auth_client):
        """GET /documents/{id} must use principal.workspace, not X-Workspace.

        If reverted: key_ws_b could access ws_a's document by spoofing X-Workspace.
        """
        # Upload as key_ws_a
        data = (_FIXTURES / "simple.pdf").read_bytes()
        upload_resp = auth_client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-API-Key": "key_ws_a"},
        )
        assert upload_resp.status_code == 202
        doc_id = upload_resp.json()["document_id"]

        # key_ws_b tries to access with spoofed X-Workspace: ws_a
        # Should get 404 (document not in ws_b) not 200
        detail_resp = auth_client.get(
            f"/api/v1/documents/{doc_id}",
            headers={"X-API-Key": "key_ws_b", "X-Workspace": "ws_a"},
        )

        # The document exists in ws_a, but key_ws_b is bound to ws_b
        # So the route should return 404 (not found in ws_b)
        assert detail_resp.status_code == 404


# ---------------------------------------------------------------------------
# SSE endpoint security: must use principal.workspace
# ---------------------------------------------------------------------------


class TestSSEEndpointSecurity:
    """Verify SSE endpoint uses principal.workspace, not X-Workspace header.

    If reverted: SSE would read workspace from X-Workspace, allowing cross-tenant
    access to run events.
    """

    def test_sse_single_key_without_registry_allowed(self, app_client, monkeypatch):
        """Single-key mode: SSE accepts OPENDOC_API_KEY alone; X-Workspace is
        ignored so the run must live in the fixed server-side workspace."""
        import uuid
        from opendoc_ai.db import get_session, init_db
        from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
        from opendoc_ai.db.repository import ensure_workspace

        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)

        init_db()
        with get_session() as session:
            # Single-key mode binds to workspace "default" (header ignored).
            ws = ensure_workspace(session, "default")
            doc_id = f"doc_{uuid.uuid4().hex[:12]}"
            version_id = f"dv_{uuid.uuid4().hex[:12]}"
            run_id = f"run_{uuid.uuid4().hex[:12]}"

            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name="test.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=16,
                    sha256="0" * 64,
                    status="succeeded",
                )
            )
            session.add(
                DocumentVersion(
                    id=version_id,
                    document_id=doc_id,
                    version_number=1,
                    source_object_key=f"validated/ws_test/{doc_id}/{version_id}/source.pdf",
                    sha256="0" * 64,
                    page_count=1,
                )
            )
            session.add(
                ProcessingRun(
                    id=run_id,
                    document_version_id=version_id,
                    workspace_id=ws.id,
                    pipeline_profile="balanced-v1",
                    engine_name="pipeline",
                    engine_version="0.1.0",
                    status="succeeded",
                    stage="done",
                    completed_pages=1,
                    total_pages=1,
                )
            )

        resp = app_client.get(
            f"/api/v1/runs/{run_id}/events",
            headers={"X-API-Key": "main", "X-Workspace": "ws_test"},
            params={"max_seconds": 0.1},
        )

        assert resp.status_code == 200

    def test_sse_uses_principal_workspace(self, app_client, monkeypatch):
        """SSE endpoint must use principal.workspace for run lookup."""
        import uuid
        from opendoc_ai.db import get_session, init_db
        from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
        from opendoc_ai.db.repository import ensure_workspace

        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:viewer")

        init_db()
        with get_session() as session:
            ws_a = ensure_workspace(session, "ws_a")
            doc_id = f"doc_{uuid.uuid4().hex[:12]}"
            version_id = f"dv_{uuid.uuid4().hex[:12]}"
            run_id = f"run_{uuid.uuid4().hex[:12]}"

            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws_a.id,
                    display_name="test.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=16,
                    sha256="0" * 64,
                    status="succeeded",
                )
            )
            session.add(
                DocumentVersion(
                    id=version_id,
                    document_id=doc_id,
                    version_number=1,
                    source_object_key=f"validated/ws_a/{doc_id}/{version_id}/source.pdf",
                    sha256="0" * 64,
                    page_count=1,
                )
            )
            session.add(
                ProcessingRun(
                    id=run_id,
                    document_version_id=version_id,
                    workspace_id=ws_a.id,
                    pipeline_profile="balanced-v1",
                    engine_name="pipeline",
                    engine_version="0.1.0",
                    status="succeeded",
                    stage="done",
                    completed_pages=1,
                    total_pages=1,
                )
            )

        # key_b (ws_b) tries to access ws_a's run with spoofed X-Workspace: ws_a
        # Should get 404 (run not in ws_b)
        resp = app_client.get(
            f"/api/v1/runs/{run_id}/events",
            headers={"X-API-Key": "key_b", "X-Workspace": "ws_a"},
            params={"max_seconds": 0.1},
        )

        assert resp.status_code == 404
