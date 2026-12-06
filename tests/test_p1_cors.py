"""P1-cors regression tests (independent of tests/test_cors.py).

Would fail if the CORS fix were reverted:
  * CORSMiddleware missing from the app, or registered innermost
    (auth/rate-limit would then see bare OPTIONS preflights and 401),
  * ``Settings.cors_origins`` / ``Settings.cors_origin_list`` removed,
  * origins hard-coded to ``"*"`` or credentials enabled,
  * ApiKeyMiddleware OPTIONS bypass removed *and* CORS not outermost.

TestClient does not enforce CORS, so the proof is the explicit
``Access-Control-*`` response headers plus the middleware stack order.
Settings are lru_cached and the middleware stack is bound at import
time — every test that changes ``OPENDOC_*`` must cache_clear +
importlib.reload the app (same pattern as conftest.app_client).
"""

from __future__ import annotations

import importlib

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from opendoc_ai.config import Settings


def _reload_app() -> TestClient:
    """Clear settings cache, reload api.app (rebinds middleware), return client."""
    import opendoc_ai.api.app as api_app
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    importlib.reload(api_app)
    return TestClient(api_app.app)


@pytest.fixture()
def client(isolated_env):
    return _reload_app()


def _preflight(
    client: TestClient,
    origin: str,
    path: str = "/api/v1/documents",
    *,
    method: str = "POST",
    req_headers: str = "x-workspace,x-api-key,idempotency-key",
):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": req_headers,
        },
    )


# ---------------------------------------------------------------------------
# Middleware presence / ordering
# ---------------------------------------------------------------------------

def test_cors_middleware_registered(client):
    """Revert removes CORSMiddleware entirely — stack must contain it."""
    import opendoc_ai.api.app as api_app

    classes = [m.cls for m in api_app.app.user_middleware]
    assert CORSMiddleware in classes


def test_cors_middleware_is_outermost(client):
    """Starlette add_middleware prepends: last-added must be at index 0.

    If CORS runs *inside* ApiKeyMiddleware, key-less preflights get 401.
    """
    import opendoc_ai.api.app as api_app

    assert api_app.app.user_middleware, "no middleware registered"
    assert api_app.app.user_middleware[0].cls is CORSMiddleware


def test_cors_never_allows_wildcard(client):
    """allow_origins must be an explicit list; '*' would defeat the fix."""
    import opendoc_ai.api.app as api_app

    cors = next(
        m for m in api_app.app.user_middleware if m.cls is CORSMiddleware
    )
    origins = cors.kwargs.get("allow_origins", [])
    assert "*" not in origins
    assert all(isinstance(o, str) and o for o in origins)


def test_cors_credentials_disabled(client):
    """Cookies must stay off (browser auth uses headers, not credentials)."""
    import opendoc_ai.api.app as api_app

    cors = next(
        m for m in api_app.app.user_middleware if m.cls is CORSMiddleware
    )
    assert cors.kwargs.get("allow_credentials") is False


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------

def test_preflight_allowed_origin_has_acao(client):
    resp = _preflight(client, "http://localhost:3000")
    assert resp.status_code in (200, 204)
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"
    allow_methods = resp.headers.get("access-control-allow-methods", "")
    assert "POST" in allow_methods
    allow_headers = (resp.headers.get("access-control-allow-headers") or "").lower()
    for h in ("x-workspace", "x-api-key", "idempotency-key", "authorization", "content-type"):
        assert h in allow_headers, f"missing {h} in {allow_headers}"


def test_preflight_disallowed_origin_not_echoed(client):
    """Disallowed origin must not receive its own origin back (no '*')."""
    resp = _preflight(client, "http://evil.example")
    acao = resp.headers.get("access-control-allow-origin")
    assert acao != "http://evil.example"
    assert acao != "*"


def test_preflight_bypasses_api_key_when_auth_on(isolated_env):
    """With OPENDOC_API_KEY set, bare OPTIONS must still succeed.

    Fails if CORS is not outermost AND the ApiKeyMiddleware OPTIONS
    bypass is gone (preflight would 401 — the original bug).
    """
    import os

    os.environ["OPENDOC_API_KEY"] = "secret-key-123"
    try:
        client = _reload_app()
        resp = _preflight(client, "http://localhost:3000")
        assert resp.status_code in (200, 204), resp.text
        assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"
        # and the request must NOT look like an auth failure
        assert resp.status_code != 401
    finally:
        os.environ.pop("OPENDOC_API_KEY", None)


def test_preflight_allow_methods_cover_read_write(client):
    resp = _preflight(client, "http://localhost:3000", method="PUT")
    allow_methods = resp.headers.get("access-control-allow-methods", "")
    for m in ("GET", "POST", "PUT", "DELETE", "PATCH"):
        assert m in allow_methods


# ---------------------------------------------------------------------------
# Actual (non-preflight) requests
# ---------------------------------------------------------------------------

def test_actual_get_allowed_origin_acao(client):
    resp = client.get("/healthz", headers={"Origin": "http://localhost:3000"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_actual_get_disallowed_origin_has_no_acao(client):
    resp = client.get("/healthz", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 200
    acao = resp.headers.get("access-control-allow-origin")
    assert acao is None or (acao != "http://evil.example" and acao != "*")


def test_actual_response_credentials_not_allowed(client):
    resp = client.get("/healthz", headers={"Origin": "http://localhost:3000"})
    assert resp.headers.get("access-control-allow-credentials") != "true"


# ---------------------------------------------------------------------------
# Env override
# ---------------------------------------------------------------------------

def test_env_origin_override(isolated_env):
    import os

    os.environ["OPENDOC_CORS_ORIGINS"] = (
        "http://localhost:3000,http://127.0.0.1:3000"
    )
    try:
        client = _reload_app()

        ok = _preflight(client, "http://127.0.0.1:3000")
        assert ok.status_code in (200, 204)
        assert ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:3000"

        bad = _preflight(client, "http://other.example")
        acao = bad.headers.get("access-control-allow-origin")
        assert acao != "http://other.example"
        assert acao != "*"
    finally:
        os.environ.pop("OPENDOC_CORS_ORIGINS", None)


# ---------------------------------------------------------------------------
# Auth not weakened
# ---------------------------------------------------------------------------

def test_get_without_api_key_still_401(isolated_env):
    """CORS must not turn into an auth bypass for real (non-OPTIONS) calls."""
    import os

    os.environ["OPENDOC_API_KEY"] = "secret-key-123"
    try:
        client = _reload_app()
        resp = client.get(
            "/api/v1/documents", headers={"Origin": "http://localhost:3000"}
        )
        assert resp.status_code == 401
        body = resp.json()
        assert body["code"] == "UNAUTHORIZED"
    finally:
        os.environ.pop("OPENDOC_API_KEY", None)


# ---------------------------------------------------------------------------
# Settings unit
# ---------------------------------------------------------------------------

def test_settings_has_cors_origins_field_default():
    s = Settings()
    assert s.cors_origins == "http://localhost:3000"
    assert s.cors_origin_list() == ["http://localhost:3000"]


def test_settings_cors_origin_list_strips_and_drops_empties():
    s = Settings(cors_origins="  http://a , http://b ,,http://c  ,")
    assert s.cors_origin_list() == ["http://a", "http://b", "http://c"]


def test_settings_cors_origin_list_empty_string():
    s = Settings(cors_origins="")
    assert s.cors_origin_list() == []
