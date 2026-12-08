"""Tests for multi-tenant authorization (Master Plan §17.4).

Single-key mode: when only OPENDOC_API_KEY is set (OPENDOC_API_KEYS empty or
unset), that key alone is the whole registry and is accepted — the request is
scoped via X-Workspace (default ``default`` / ``owner``).  When
OPENDOC_API_KEYS is non-empty, every key (including the global one) must appear
in the registry to be bound to a workspace/role.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from starlette.testclient import TestClient

from opendoc_ai.api.authz import (
    ROLE_MATRIX,
    VALID_ACTIONS,
    VALID_ROLES,
    Principal,
    check,
    require_authorization,
    require_workspace,
    resolve_workspace,
)


def _make_request(headers: dict | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/test",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    return Request(scope)


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.get("/read")
    def read_doc(request: Request):
        p = require_authorization(request, "documents:read")
        return {"workspace": p.workspace, "role": p.role}

    @app.get("/upload")
    def upload(request: Request):
        p = require_authorization(request, "documents:write")
        return {"workspace": p.workspace, "role": p.role}

    @app.get("/delete")
    def delete(request: Request):
        p = require_authorization(request, "documents:delete")
        return {"workspace": p.workspace, "role": p.role}

    @app.get("/review")
    def review(request: Request):
        p = require_authorization(request, "review:write")
        return {"workspace": p.workspace, "role": p.role}

    @app.get("/artifact")
    def artifact(request: Request):
        p = require_authorization(request, "artifacts:read")
        return {"workspace": p.workspace, "role": p.role}

    @app.get("/ws_a/resource")
    def ws_a_resource(request: Request):
        p = require_authorization(request, "documents:read")
        require_workspace(p, "ws_a")
        return {"workspace": p.workspace, "role": p.role}

    return app


@pytest.fixture()
def client():
    return TestClient(_build_app())


# ---------------------------------------------------------------------------
# check() role matrix
# ---------------------------------------------------------------------------

class TestCheckRoleMatrix:
    def test_owner_has_all_permissions(self):
        for action in VALID_ACTIONS:
            assert check("owner", action) is True

    def test_reviewer_permissions(self):
        assert check("reviewer", "documents:read") is True
        assert check("reviewer", "review:write") is True
        assert check("reviewer", "artifacts:read") is True
        assert check("reviewer", "documents:write") is False
        assert check("reviewer", "documents:delete") is False

    def test_viewer_permissions(self):
        assert check("viewer", "documents:read") is True
        assert check("viewer", "documents:write") is False
        assert check("viewer", "documents:delete") is False
        assert check("viewer", "review:write") is False
        assert check("viewer", "artifacts:read") is False

    def test_invalid_role_returns_false(self):
        assert check("admin", "documents:read") is False
        assert check("", "documents:read") is False

    def test_invalid_action_returns_false(self):
        assert check("owner", "admin:all") is False
        assert check("owner", "") is False

    def test_matrix_matches_spec_17_4(self):
        assert VALID_ROLES == {"owner", "reviewer", "viewer"}
        assert ROLE_MATRIX["owner"] == {
            "documents:read", "documents:write", "documents:delete",
            "review:write", "artifacts:read",
        }
        assert ROLE_MATRIX["reviewer"] == {
            "documents:read", "review:write", "artifacts:read",
        }
        assert ROLE_MATRIX["viewer"] == {"documents:read"}


# ---------------------------------------------------------------------------
# resolve_workspace() — auth disabled (backward compat)
# ---------------------------------------------------------------------------

class TestResolveWorkspaceAuthOff:
    def test_default_workspace_when_no_header(self, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        req = _make_request()
        p = resolve_workspace(req)
        assert p.workspace == "default"
        assert p.role == "owner"

    def test_workspace_from_header(self, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        req = _make_request({"X-Workspace": "acme-corp"})
        p = resolve_workspace(req)
        assert p.workspace == "acme-corp"
        assert p.role == "owner"


# ---------------------------------------------------------------------------
# resolve_workspace() — auth enabled
# ---------------------------------------------------------------------------

class TestResolveWorkspaceAuthOn:
    def test_missing_key_returns_401(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "secret123")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        req = _make_request()
        with pytest.raises(HTTPException) as exc_info:
            resolve_workspace(req)
        assert exc_info.value.status_code == 401

    def test_wrong_key_returns_401(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "secret123")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        req = _make_request({"X-API-Key": "wrong"})
        with pytest.raises(HTTPException) as exc_info:
            resolve_workspace(req)
        assert exc_info.value.status_code == 401

    def test_correct_key_with_registry(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
        monkeypatch.setenv("OPENDOC_API_KEYS", "main-key:ws_acme:owner,review-key:ws_acme:reviewer")
        req = _make_request({"X-API-Key": "main-key"})
        p = resolve_workspace(req)
        assert p.workspace == "ws_acme"
        assert p.role == "owner"

    def test_registry_key_resolves_role(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:ws_beta:reviewer,view-key:ws_beta:viewer")
        req = _make_request({"X-API-Key": "rev-key"})
        p = resolve_workspace(req)
        assert p.workspace == "ws_beta"
        assert p.role == "reviewer"

    def test_viewer_key(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
        monkeypatch.setenv("OPENDOC_API_KEYS", "view-key:ws_global:viewer")
        req = _make_request({"X-API-Key": "view-key"})
        p = resolve_workspace(req)
        assert p.workspace == "ws_global"
        assert p.role == "viewer"

    def test_single_key_without_registry_accepted(self, monkeypatch):
        """OPENDOC_API_KEY alone is the whole registry: the key is valid but
        X-Workspace is IGNORED (fixed server-side workspace, no spoofing)."""
        monkeypatch.setenv("OPENDOC_API_KEY", "simple-key")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        req = _make_request({"X-API-Key": "simple-key", "X-Workspace": "my-ws"})
        p = resolve_workspace(req)
        assert p.workspace == "default"
        assert p.role == "owner"
        assert p.api_key == "simple-key"

    def test_single_key_without_registry_defaults_workspace(self, monkeypatch):
        """No X-Workspace header → default workspace, still owner."""
        monkeypatch.setenv("OPENDOC_API_KEY", "simple-key")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        req = _make_request({"X-API-Key": "simple-key"})
        p = resolve_workspace(req)
        assert p.workspace == "default"
        assert p.role == "owner"

    def test_global_key_not_in_nonempty_registry_rejected(self, monkeypatch):
        """When OPENDOC_API_KEYS is non-empty, the global key must appear in it."""
        monkeypatch.setenv("OPENDOC_API_KEY", "simple-key")
        monkeypatch.setenv("OPENDOC_API_KEYS", "other:ws_x:owner")
        req = _make_request({"X-API-Key": "simple-key", "X-Workspace": "my-ws"})
        with pytest.raises(HTTPException) as exc_info:
            resolve_workspace(req)
        assert exc_info.value.status_code == 401

    def test_global_key_in_registry_binds_workspace(self, monkeypatch):
        """Global key present in the registry: registry binding wins and the
        client-supplied X-Workspace header is ignored."""
        monkeypatch.setenv("OPENDOC_API_KEY", "testkey")
        monkeypatch.setenv("OPENDOC_API_KEYS", "testkey:ws_acme:owner")
        req = _make_request({"X-API-Key": "testkey", "X-Workspace": "other_tenant"})
        p = resolve_workspace(req)
        assert p.workspace == "ws_acme"
        assert p.role == "owner"

    def test_does_not_trust_workspace_header_with_registry(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:ws_locked:reviewer")
        req = _make_request({"X-API-Key": "k1", "X-Workspace": "ws_evil"})
        p = resolve_workspace(req)
        assert p.workspace == "ws_locked"
        assert p.role == "reviewer"


# ---------------------------------------------------------------------------
# Cross-tenant 403 via require_authorization
# ---------------------------------------------------------------------------

class TestCrossTenantAndRoleEnforcement:
    def test_viewer_cannot_upload(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "viewer-key:ws_a:viewer")
        resp = client.get("/upload", headers={"X-API-Key": "viewer-key"})
        assert resp.status_code == 403

    def test_reviewer_cannot_upload(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:ws_a:reviewer")
        resp = client.get("/upload", headers={"X-API-Key": "rev-key"})
        assert resp.status_code == 403

    def test_reviewer_cannot_delete(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:ws_a:reviewer")
        resp = client.get("/delete", headers={"X-API-Key": "rev-key"})
        assert resp.status_code == 403

    def test_viewer_cannot_review(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "viewer-key:ws_a:viewer")
        resp = client.get("/review", headers={"X-API-Key": "viewer-key"})
        assert resp.status_code == 403

    def test_viewer_cannot_read_artifact(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "viewer-key:ws_a:viewer")
        resp = client.get("/artifact", headers={"X-API-Key": "viewer-key"})
        assert resp.status_code == 403

    def test_owner_can_upload(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "owner-key:ws_a:owner")
        resp = client.get("/upload", headers={"X-API-Key": "owner-key"})
        assert resp.status_code == 200
        assert resp.json()["role"] == "owner"

    def test_owner_can_delete(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "owner-key:ws_a:owner")
        resp = client.get("/delete", headers={"X-API-Key": "owner-key"})
        assert resp.status_code == 200

    def test_reviewer_can_read(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:ws_a:reviewer")
        resp = client.get("/read", headers={"X-API-Key": "rev-key"})
        assert resp.status_code == 200
        assert resp.json()["role"] == "reviewer"

    def test_reviewer_can_review(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:ws_a:reviewer")
        resp = client.get("/review", headers={"X-API-Key": "rev-key"})
        assert resp.status_code == 200

    def test_cross_tenant_isolation(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:owner")
        resp_a = client.get("/read", headers={"X-API-Key": "key_a"})
        resp_b = client.get("/read", headers={"X-API-Key": "key_b"})
        assert resp_a.status_code == 200
        assert resp_b.status_code == 200
        assert resp_a.json()["workspace"] == "ws_a"
        assert resp_b.json()["workspace"] == "ws_b"
        assert resp_a.json()["workspace"] != resp_b.json()["workspace"]

    def test_auth_off_allows_all(self, client, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        assert client.get("/read").status_code == 200
        assert client.get("/upload").status_code == 200
        assert client.get("/delete").status_code == 200
        assert client.get("/review").status_code == 200
        assert client.get("/artifact").status_code == 200


class TestRequireWorkspace:
    def test_same_workspace_passes(self):
        p = Principal(workspace="ws_a", role="viewer")
        require_workspace(p, "ws_a")

    def test_cross_tenant_raises_403(self):
        p = Principal(workspace="ws_a", role="owner")
        with pytest.raises(HTTPException) as exc_info:
            require_workspace(p, "ws_b")
        assert exc_info.value.status_code == 403

    def test_cross_tenant_403_via_api(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:owner")
        ok = client.get("/ws_a/resource", headers={"X-API-Key": "key_a"})
        assert ok.status_code == 200
        denied = client.get("/ws_a/resource", headers={"X-API-Key": "key_b"})
        assert denied.status_code == 403

    def test_cross_tenant_403_even_with_spoofed_header(self, client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_b:ws_b:owner")
        denied = client.get(
            "/ws_a/resource",
            headers={"X-API-Key": "key_b", "X-Workspace": "ws_a"},
        )
        assert denied.status_code == 403


class TestPrincipalId:
    def test_does_not_leak_api_key(self):
        p = Principal(workspace="ws_a", role="owner", api_key="super-secret-key")
        assert "super-secret-key" not in p.principal_id
        assert p.principal_id.startswith("key_")

    def test_stable_across_principals(self):
        p1 = Principal(workspace="ws_a", role="owner", api_key="same-key")
        p2 = Principal(workspace="ws_b", role="viewer", api_key="same-key")
        assert p1.principal_id == p2.principal_id

    def test_local_principal_without_key(self):
        p = Principal(workspace="ws_a", role="owner")
        assert p.principal_id == "local:ws_a:owner"


# ---------------------------------------------------------------------------
# Route wiring (api/app.py): workspace comes from the principal, never from
# the client-supplied X-Workspace header when auth is enabled.
# ---------------------------------------------------------------------------

_FIXTURES = Path(__file__).parent / "fixtures"


class TestRoutesUsePrincipalWorkspace:
    """Integration tests against the real control-plane app (conftest's
    ``app_client`` fixture: isolated DB/data dir, auth env cleared on reload)."""

    @pytest.fixture()
    def auth_client(self, app_client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv(
            "OPENDOC_API_KEYS",
            "key1:ws_a:owner,key2:ws_b:viewer",
        )
        return app_client

    def _upload(self, client, api_key: str, workspace: str) -> str:
        data = (_FIXTURES / "simple.pdf").read_bytes()
        resp = client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-API-Key": api_key, "X-Workspace": workspace},
        )
        assert resp.status_code == 202, resp.text
        return resp.json()["document_id"]

    def test_routes_use_principal_workspace_not_header(self, auth_client):
        """Upload as key1 (ws_a); a listing by key2 (ws_b) must not see it,
        even when key2 spoofs X-Workspace: ws_a."""
        doc_id = self._upload(auth_client, "key1", "ws_a")

        listing = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "key2", "X-Workspace": "ws_a"},
        )
        assert listing.status_code == 200
        ids = [item["document_id"] for item in listing.json()["items"]]
        assert doc_id not in ids

        mine = auth_client.get("/api/v1/documents", headers={"X-API-Key": "key1"})
        assert mine.status_code == 200
        assert doc_id in [item["document_id"] for item in mine.json()["items"]]

    def test_routes_reject_cross_tenant_via_header(self, auth_client):
        """key1 is bound to ws_a: spoofing X-Workspace: ws_b must not move the
        request into ws_b (nor hide the ws_a document)."""
        doc_id = self._upload(auth_client, "key1", "ws_a")

        detail = auth_client.get(
            f"/api/v1/documents/{doc_id}",
            headers={"X-API-Key": "key1", "X-Workspace": "ws_b"},
        )
        assert detail.status_code == 200
        assert detail.json()["document_id"] == doc_id

        listing = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "key1", "X-Workspace": "ws_b"},
        )
        assert listing.status_code == 200
        assert doc_id in [item["document_id"] for item in listing.json()["items"]]

    def test_viewer_cannot_write(self, auth_client):
        """viewer role has no documents:write — POST /documents must be 403."""
        data = (_FIXTURES / "simple.pdf").read_bytes()
        resp = auth_client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-API-Key": "key2"},
        )
        assert resp.status_code == 403
        assert "insufficient_permissions" in str(resp.json())

    def test_single_key_without_registry_allowed_on_route(self, auth_client, monkeypatch):
        """Empty registry → single-key mode: the global key is accepted (no 401)
        and X-Workspace is ignored (fixed workspace)."""
        monkeypatch.setenv("OPENDOC_API_KEYS", "")

        resp = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "main", "X-Workspace": "any-tenant"},
        )

        assert resp.status_code == 200

    def test_global_key_not_in_registry_rejected_on_route(self, auth_client, monkeypatch):
        """Non-empty registry without the global key → 401 (registry enforced)."""
        monkeypatch.setenv("OPENDOC_API_KEYS", "other-key:ws_x:owner")
        resp = auth_client.get(
            "/api/v1/documents",
            headers={"X-API-Key": "main", "X-Workspace": "any_tenant"},
        )
        assert resp.status_code == 401

    def test_dev_mode_x_workspace_still_works(self, app_client, monkeypatch):
        """Auth disabled: X-Workspace header still scopes the request."""
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        data = (_FIXTURES / "simple.pdf").read_bytes()
        resp = app_client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-Workspace": "my_ws"},
        )
        assert resp.status_code == 202
        doc_id = resp.json()["document_id"]
        listing = app_client.get("/api/v1/documents", headers={"X-Workspace": "my_ws"})
        assert doc_id in [item["document_id"] for item in listing.json()["items"]]
        other = app_client.get("/api/v1/documents", headers={"X-Workspace": "other_ws"})
        assert doc_id not in [item["document_id"] for item in other.json()["items"]]
