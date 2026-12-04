"""Tests for API-key authentication and workspace extraction."""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, Request
from starlette.testclient import TestClient

from opendoc_ai.api.auth import ApiKeyMiddleware, require_api_key


def _build_app(use_dependency: bool = False) -> FastAPI:
    """Build a tiny FastAPI app that uses either the dependency or the middleware."""
    app = FastAPI()
    if use_dependency:
        @app.get("/protected")
        def protected(workspace: str = Depends(require_api_key)):
            return {"workspace": workspace}
    else:
        app.add_middleware(ApiKeyMiddleware)

        @app.get("/protected")
        def protected(request: Request):
            return {"workspace": request.state.workspace}

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    return app


@pytest.fixture
def client_dep():
    """TestClient using the FastAPI dependency shape."""
    return TestClient(_build_app(use_dependency=True))


@pytest.fixture
def client_mw():
    """TestClient using the ASGI middleware shape."""
    return TestClient(_build_app(use_dependency=False))


# ---------------------------------------------------------------------------
# Tests: dependency shape
# ---------------------------------------------------------------------------

def test_dependency_no_env_key_allows_request(client_dep, monkeypatch):
    """When OPENDOC_API_KEY is unset, requests are allowed (local mode)."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    response = client_dep.get("/protected")
    assert response.status_code == 200
    assert response.json()["workspace"] == "default"


def test_dependency_missing_header_returns_401(client_dep, monkeypatch):
    """When the env key is set but the header is missing, return 401."""
    monkeypatch.setenv("OPENDOC_API_KEY", "secret-key-123")
    response = client_dep.get("/protected")
    assert response.status_code == 401


def test_dependency_wrong_key_returns_401(client_dep, monkeypatch):
    """When the env key is set but the header value is wrong, return 401."""
    monkeypatch.setenv("OPENDOC_API_KEY", "secret-key-123")
    response = client_dep.get("/protected", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 401


def test_dependency_correct_key_returns_200(client_dep, monkeypatch):
    """When the env key matches the header, the request succeeds."""
    monkeypatch.setenv("OPENDOC_API_KEY", "secret-key-123")
    response = client_dep.get("/protected", headers={"X-API-Key": "secret-key-123"})
    assert response.status_code == 200
    assert response.json()["workspace"] == "default"


def test_dependency_workspace_extraction(client_dep, monkeypatch):
    """X-Workspace header is extracted into the returned workspace value."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    response = client_dep.get("/protected", headers={"X-Workspace": "acme-corp"})
    assert response.status_code == 200
    assert response.json()["workspace"] == "acme-corp"


# ---------------------------------------------------------------------------
# Tests: middleware shape
# ---------------------------------------------------------------------------

def test_middleware_no_env_key_allows_request(client_mw, monkeypatch):
    """Middleware: when OPENDOC_API_KEY is unset, requests pass through."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    response = client_mw.get("/protected")
    assert response.status_code == 200
    assert response.json()["workspace"] == "default"


def test_middleware_missing_header_returns_401(client_mw, monkeypatch):
    """Middleware: missing header when key is configured returns 401."""
    monkeypatch.setenv("OPENDOC_API_KEY", "mw-secret")
    response = client_mw.get("/protected")
    assert response.status_code == 401


def test_middleware_wrong_key_returns_401(client_mw, monkeypatch):
    """Middleware: wrong key returns 401."""
    monkeypatch.setenv("OPENDOC_API_KEY", "mw-secret")
    response = client_mw.get("/protected", headers={"X-API-Key": "bad"})
    assert response.status_code == 401


def test_middleware_correct_key_returns_200(client_mw, monkeypatch):
    """Middleware: correct key allows the request and sets workspace."""
    monkeypatch.setenv("OPENDOC_API_KEY", "mw-secret")
    response = client_mw.get(
        "/protected",
        headers={"X-API-Key": "mw-secret", "X-Workspace": "tenant-1"},
    )
    assert response.status_code == 200
    assert response.json()["workspace"] == "tenant-1"


def test_middleware_workspace_default(client_mw, monkeypatch):
    """Middleware: missing X-Workspace defaults to 'default'."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    response = client_mw.get("/protected")
    assert response.status_code == 200
    assert response.json()["workspace"] == "default"
