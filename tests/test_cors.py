"""CORS configuration tests (P1-cors).

TestClient does not enforce CORS, so the only proof is the explicit
``Access-Control-*`` response headers. Settings are lru_cached and the
app middleware stack is bound at import time — every test that changes
``OPENDOC_CORS_ORIGINS`` or ``OPENDOC_API_KEY`` must cache_clear +
importlib.reload the app (same pattern as conftest.app_client).
"""

from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient

from opendoc_ai.config import Settings, get_settings


def _reload_app(monkeypatch) -> TestClient:
    """Clear settings cache, reload api.app (rebinds middleware), return client."""
    import opendoc_ai.api.app as api_app
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    importlib.reload(api_app)
    return TestClient(api_app.app)


@pytest.fixture()
def client(isolated_env):
    return _reload_app(None)


def _preflight(client: TestClient, origin: str, path: str = "/api/v1/documents"):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-workspace,x-api-key,idempotency-key",
        },
    )


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------

def test_preflight_default_origin(client):
    resp = _preflight(client, "http://localhost:3000")
    assert resp.status_code in (200, 204)
    assert resp.headers.get("Access-Control-Allow-Origin") == "http://localhost:3000"
    allow_methods = resp.headers.get("Access-Control-Allow-Methods", "")
    assert "POST" in allow_methods
    allow_headers = (resp.headers.get("Access-Control-Allow-Headers") or "").lower()
    assert "x-workspace" in allow_headers
    assert "x-api-key" in allow_headers
    assert "idempotency-key" in allow_headers


def test_preflight_bypasses_api_key(isolated_env, monkeypatch):
    """Preflights carry no X-API-Key; with auth enabled they must still pass."""
    monkeypatch.setenv("OPENDOC_API_KEY", "secret-key-123")
    client = _reload_app(monkeypatch)
    resp = _preflight(client, "http://localhost:3000")
    assert resp.status_code in (200, 204)
    assert resp.headers.get("Access-Control-Allow-Origin") == "http://localhost:3000"


# ---------------------------------------------------------------------------
# Actual (non-preflight) requests
# ---------------------------------------------------------------------------

def test_actual_request_has_acao(client):
    resp = client.get("/healthz", headers={"Origin": "http://localhost:3000"})
    assert resp.status_code == 200
    assert resp.headers.get("Access-Control-Allow-Origin") == "http://localhost:3000"


def test_disallowed_origin_not_echoed(client):
    resp = client.get("/healthz", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 200
    acao = resp.headers.get("Access-Control-Allow-Origin")
    assert acao != "http://evil.example"
    assert acao != "*"


def test_credentials_not_allowed(client):
    resp = client.get("/healthz", headers={"Origin": "http://localhost:3000"})
    assert resp.headers.get("Access-Control-Allow-Credentials") != "true"


# ---------------------------------------------------------------------------
# Env override
# ---------------------------------------------------------------------------

def test_env_origin_override(isolated_env, monkeypatch):
    monkeypatch.setenv(
        "OPENDOC_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    )
    client = _reload_app(monkeypatch)

    resp = _preflight(client, "http://127.0.0.1:3000")
    assert resp.status_code in (200, 204)
    assert resp.headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:3000"

    bad = _preflight(client, "http://other")
    assert bad.headers.get("Access-Control-Allow-Origin") != "http://other"


# ---------------------------------------------------------------------------
# Auth not weakened (regression)
# ---------------------------------------------------------------------------

def test_auth_still_401_without_key(isolated_env, monkeypatch):
    """GET without X-API-Key still returns the 401 envelope when auth is on."""
    monkeypatch.setenv("OPENDOC_API_KEY", "secret-key-123")
    client = _reload_app(monkeypatch)
    resp = client.get(
        "/api/v1/documents", headers={"Origin": "http://localhost:3000"}
    )
    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "UNAUTHORIZED"


# ---------------------------------------------------------------------------
# Settings unit
# ---------------------------------------------------------------------------

def test_cors_origin_list_parses_comma_string():
    settings = Settings(cors_origins="http://a, http://b ,")
    assert settings.cors_origin_list() == ["http://a", "http://b"]


def test_cors_origin_list_default():
    assert get_settings().cors_origin_list() == ["http://localhost:3000"]
