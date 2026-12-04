"""Tests for multi-tenant authorization (Master Plan §17.4)."""

from __future__ import annotations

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

    def test_correct_key_without_registry_fallback(self, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "simple-key")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        req = _make_request({"X-API-Key": "simple-key", "X-Workspace": "my-ws"})
        p = resolve_workspace(req)
        assert p.workspace == "my-ws"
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
