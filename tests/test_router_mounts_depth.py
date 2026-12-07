"""TEST-DEPTH for router-mounts (WIRE-2).

Complements ``tests/test_router_mounts.py`` (first pass: route presence +
happy-path smoke) with edge cases that pass missed. Everything here drives the
real shared ``opendoc_ai.api.app`` singleton — production CORS / API-key
middleware and the production error handlers — across every WIRE-2 route:

- mount integrity (each route exactly once, wrong method → 405, handlers present)
- error envelope shape (``code`` / ``message`` / ``request_id`` / ``details``)
  on 401 / 403 / 404 / 409 / 422
- authz on the mounted app (missing / invalid / unregistered key, role matrix)
- workspace isolation with API keys (incl. spoofed ``X-Workspace``)
- empty inputs (blank bodies, empty lists, runs without artifacts)
- unicode / Vietnamese through search, QA, and feedback
- feature-flag off path (``OPENDOC_LLM_PROVIDER`` unset or incomplete → offline)

Sibling depth files exercise the routers on standalone FastAPI apps; this file
is specifically about the *mounted* surface (middleware + handlers + all
routers together). No network: the LLM provider env is always cleared or left
incomplete so ``LlmClient.from_env`` raises before any socket is opened.
"""

from __future__ import annotations

import importlib
import json
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"

# Distinctive phrases from tests/fixtures/simple.pdf (make_fixtures.py).
HELLO = "Hello OpenDoc"

# Vietnamese content used for unicode round-trips through the mounted app.
VIET_TEXT = "Hóa đơn số: HD-2026-001, tổng cộng 1.000.000 VND"
VIET_QUERY = "hóa đơn"
VIET_QUESTION = "tổng cộng bao nhiêu?"

# (method, path) pairs that must exist exactly once after WIRE-2.
EXPECTED_ROUTES = {
    ("POST", "/api/v1/runs/{run_id}/questions"),
    ("GET", "/api/v1/runs/{run_id}/classifications"),
    ("POST", "/api/v1/runs/{run_id}/classify"),
    ("POST", "/api/v1/search"),
    ("POST", "/api/v1/documents/{document_id}/index"),
    ("POST", "/api/v1/runs/{run_id}/feedback"),
    ("GET", "/api/v1/runs/{run_id}/feedback"),
}

ERROR_ENVELOPE_KEYS = {"code", "message", "request_id", "details"}


# ---------------------------------------------------------------------------
# Route introspection (same flatten-walk as the first pass)
# ---------------------------------------------------------------------------


def _iter_routes(routes):
    for route in routes:
        if getattr(route, "path", None):
            yield route
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _iter_routes(getattr(inner, "routes", []))


def _route_pair_list(app) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for route in _iter_routes(app.routes):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if not path:
            continue
        for method in methods:
            pairs.append((str(method).upper(), path))
    return pairs


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_app():
    """Freshly imported control-plane app (module-level wiring only)."""
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    return api_app.app


@pytest.fixture()
def client(isolated_env, monkeypatch):
    """TestClient over the reloaded control-plane app with a fresh DB."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as test_client:
        yield test_client


def _auth_client(monkeypatch, keys: str, *, api_key: str = "main-key") -> TestClient:
    """Reload ``api.app`` with auth enabled (installs ``ApiKeyMiddleware``)."""
    monkeypatch.setenv("OPENDOC_API_KEY", api_key)
    monkeypatch.setenv("OPENDOC_API_KEYS", keys)
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    return TestClient(api_app.app)


def _clear_settings_cache() -> None:
    from opendoc_ai.config import get_settings

    get_settings.cache_clear()


def _assert_envelope(
    resp,
    *,
    status: int,
    code: str | None = None,
    message: str | None = None,
    require_request_id: bool = True,
) -> dict:
    """Assert the production error envelope shape and return the body."""
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == ERROR_ENVELOPE_KEYS, sorted(body)
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str)
    assert isinstance(body["request_id"], str)
    assert isinstance(body["details"], dict)
    if require_request_id:
        assert body["request_id"], "route-level errors must carry a request_id"
    if code is not None:
        assert body["code"] == code, body
    if message is not None:
        assert body["message"] == message, body
    return body


def _seed_bare_run(
    *,
    run_id: str,
    doc_id: str,
    workspace: str = "default",
    status: str = "succeeded",
) -> str:
    """Create workspace / document / version / run rows (no canonical artifact)."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=0,
                sha256="0" * 64,
                status=status,
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/{workspace}/{doc_id}/dv_{doc_id}/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status=status,
                total_pages=1,
                completed_pages=1 if status == "succeeded" else 0,
            )
        )
    return run_id


def _seed_ready(
    *,
    run_id: str,
    doc_id: str,
    workspace: str = "default",
    text: str = VIET_TEXT,
) -> str:
    """Insert a succeeded document/run + canonical artifact.

    Returns the document id. Mirrors the worker's artifact layout (object key
    ``runs/{run_id}/canonical_document`` + an ``artifacts`` row) so QA,
    classify, and index all see the same ready state.
    """
    from opendoc_ai.config import get_settings
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import add_artifact, ensure_workspace
    from opendoc_ai.export.json_export import to_json_bytes
    from opendoc_ai.schemas import (
        BBox,
        CanonicalDocument,
        DocumentMeta,
        Element,
        ElementType,
        Page,
        Processing,
        Provenance,
    )
    from opendoc_ai.storage.factory import get_store

    init_db()
    now = datetime.now(timezone.utc)
    canonical = CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id=doc_id,
            source_name="depth.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=1,
        ),
        processing=Processing(
            processing_run_id=run_id,
            engine="pipeline",
            engine_version="0.1.0",
            started_at=now,
            completed_at=now,
        ),
        pages=[
            Page(
                page_number=1,
                width=300,
                height=400,
                elements=[
                    Element(
                        id="e0",
                        type=ElementType.paragraph,
                        text=text,
                        reading_order=0,
                        bbox=BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.1),
                        provenance=Provenance(engine="native-pdf", page_number=1),
                    )
                ],
            )
        ],
    )
    payload = to_json_bytes(canonical)
    key = f"runs/{run_id}/canonical_document"
    store = get_store()
    store.put(key, payload, content_type="application/json")

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="depth.pdf",
                mime_type="application/pdf",
                file_size_bytes=len(payload),
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/{workspace}/{doc_id}/dv_{doc_id}/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="succeeded",
                stage="done",
                result_key=key,
                completed_pages=1,
                total_pages=1,
            )
        )
        add_artifact(
            session,
            run_id=run_id,
            artifact_type="canonical_document",
            object_key=key,
            mime_type="application/json",
            size_bytes=len(payload),
        )
    return doc_id


def _index(client, doc_id: str, workspace: str = "default", **headers):
    return client.post(
        f"/api/v1/documents/{doc_id}/index",
        headers={"X-Workspace": workspace, **headers},
    )


def _search(client, payload: dict, workspace: str = "default", **headers):
    return client.post(
        "/api/v1/search",
        json=payload,
        headers={"X-Workspace": workspace, **headers},
    )


# ---------------------------------------------------------------------------
# Mount integrity
# ---------------------------------------------------------------------------


def test_each_new_route_registered_exactly_once(api_app):
    """Guards against a double ``include_router`` (duplicate route entries)."""
    counts: Counter = Counter(_route_pair_list(api_app))
    for pair in sorted(EXPECTED_ROUTES):
        assert counts[pair] == 1, f"{pair} registered {counts[pair]} times"


def test_production_error_handlers_are_registered(api_app):
    """The mounted app must use the production envelope handlers, not defaults."""
    assert HTTPException in api_app.exception_handlers
    assert RequestValidationError in api_app.exception_handlers
    assert Exception in api_app.exception_handlers
    http_handler = api_app.exception_handlers[HTTPException]
    assert getattr(http_handler, "__name__", "") == "http_exception_handler"
    val_handler = api_app.exception_handlers[RequestValidationError]
    assert getattr(val_handler, "__name__", "") == "validation_exception_handler"


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/search"),
        ("GET", "/api/v1/runs/run_x/questions"),
        ("GET", "/api/v1/runs/run_x/classify"),
        ("GET", "/api/v1/documents/doc_x/index"),
        ("POST", "/api/v1/runs/run_x/classifications"),
        ("PUT", "/api/v1/runs/run_x/feedback"),
        ("DELETE", "/api/v1/runs/run_x/feedback"),
    ],
)
def test_wrong_method_returns_405_not_500(client, method, path):
    """Path matches but method does not → 405, never a 5xx or a silent 200."""
    resp = client.request(method, path, json={})
    assert resp.status_code == 405, resp.text


def test_healthz_still_served_alongside_new_routes(client):
    """Mounting the feature routers must not shadow the liveness probe."""
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# Error envelope shape (production handlers on the real app)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/api/v1/runs/run_missing/questions", {"question": "x?"}),
        ("GET", "/api/v1/runs/run_missing/classifications", None),
        ("POST", "/api/v1/runs/run_missing/classify", None),
        ("GET", "/api/v1/runs/run_missing/feedback", None),
        (
            "POST",
            "/api/v1/runs/run_missing/feedback",
            {"corrections": [{"field_name": "a", "new_value": "b"}]},
        ),
    ],
)
def test_unknown_run_404_envelope_on_each_route(client, method, path, body):
    resp = client.request(method, path, json=body)
    _assert_envelope(resp, status=404, code="RUN_NOT_FOUND", message="run_not_found")


def test_unknown_document_index_404_envelope(client):
    resp = client.post("/api/v1/documents/doc_missing/index")
    _assert_envelope(
        resp, status=404, code="DOCUMENT_NOT_FOUND", message="document_not_found"
    )


def test_blank_question_422_invalid_input_envelope(client):
    """Whitespace-only body passes pydantic (min_length) but fails the handler strip."""
    resp = client.post(
        "/api/v1/runs/run_x/questions", json={"question": "   "}
    )
    _assert_envelope(resp, status=422, code="INVALID_INPUT", message="question_invalid")


@pytest.mark.parametrize(
    "payload",
    [{}, {"question": ""}],
)
def test_empty_question_422_validation_error_envelope(client, payload):
    resp = client.post("/api/v1/runs/run_x/questions", json=payload)
    _assert_envelope(
        resp, status=422, code="VALIDATION_ERROR", message="request_validation_failed"
    )
    body = resp.json()
    assert body["details"]["errors"], "pydantic errors must be listed in details"


@pytest.mark.parametrize("payload", [{"query": ""}, {"query": "   "}])
def test_blank_search_query_422_validation_error_envelope(client, payload):
    resp = client.post("/api/v1/search", json=payload)
    _assert_envelope(
        resp, status=422, code="VALIDATION_ERROR", message="request_validation_failed"
    )


@pytest.mark.parametrize(
    "payload",
    [{}, {"corrections": []}],
)
def test_empty_feedback_422_validation_error_envelope(client, payload):
    resp = client.post("/api/v1/runs/run_x/feedback", json=payload)
    _assert_envelope(
        resp, status=422, code="VALIDATION_ERROR", message="request_validation_failed"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/search",
        "/api/v1/runs/run_x/questions",
        "/api/v1/runs/run_x/feedback",
    ],
)
def test_missing_body_422_validation_error_envelope(client, path):
    """POST with no JSON body at all → 422 envelope, not 415/500."""
    resp = client.post(path)
    _assert_envelope(
        resp, status=422, code="VALIDATION_ERROR", message="request_validation_failed"
    )


def test_not_ready_409_envelope_shape(client, make_run):
    """First pass only checked the code loosely — assert the full envelope."""
    make_run(run_id="run_depth_q", doc_id="doc_depth_q", status="queued")
    resp = client.post("/api/v1/runs/run_depth_q/classify")
    _assert_envelope(resp, status=409, code="RESULT_NOT_READY")
    assert resp.json()["message"].startswith("result_not_ready")


def test_request_id_header_echoed_on_route_error(client):
    resp = client.post(
        "/api/v1/runs/run_missing/questions",
        json={"question": "x?"},
        headers={"x-request-id": "depth-rid-echo"},
    )
    body = _assert_envelope(resp, status=404)
    assert body["request_id"] == "depth-rid-echo"


def test_request_id_generated_when_absent(client):
    resp = client.post("/api/v1/runs/run_missing/questions", json={"question": "x?"})
    body = _assert_envelope(resp, status=404)
    assert body["request_id"].startswith("req_")


def test_success_bodies_are_not_error_envelopes(client, make_run):
    """200 responses use their own schemas — never the error envelope keys."""
    make_run(run_id="run_depth_ok", doc_id="doc_depth_ok", status="succeeded")

    classified_empty = client.get("/api/v1/runs/run_depth_ok/classifications")
    assert classified_empty.status_code == 200
    assert set(classified_empty.json()) == {"items", "total"}

    feedback_empty = client.get("/api/v1/runs/run_depth_ok/feedback")
    assert feedback_empty.status_code == 200
    assert set(feedback_empty.json()) == {"corrections"}

    search_empty = _search(client, {"query": HELLO})
    assert search_empty.status_code == 200
    assert set(search_empty.json()) == {"hits"}


# ---------------------------------------------------------------------------
# Authz on the mounted app (middleware + Depends)
# ---------------------------------------------------------------------------


# (method, path, json-body) covering every WIRE-2 route.
_ALL_NEW_ROUTE_CALLS = [
    ("POST", "/api/v1/runs/run_x/questions", {"question": "x?"}),
    ("GET", "/api/v1/runs/run_x/classifications", None),
    ("POST", "/api/v1/runs/run_x/classify", None),
    ("POST", "/api/v1/search", {"query": "hi"}),
    ("POST", "/api/v1/documents/doc_x/index", None),
    (
        "POST",
        "/api/v1/runs/run_x/feedback",
        {"corrections": [{"field_name": "a", "new_value": "b"}]},
    ),
    ("GET", "/api/v1/runs/run_x/feedback", None),
]


def test_missing_api_key_401_on_all_new_routes(isolated_env, monkeypatch):
    with _auth_client(monkeypatch, "owner-key:default:owner") as client:
        for method, path, body in _ALL_NEW_ROUTE_CALLS:
            resp = client.request(method, path, json=body)
            assert resp.status_code == 401, (path, resp.text)
            payload = resp.json()
            assert set(payload) == ERROR_ENVELOPE_KEYS, sorted(payload)
            assert payload["code"] == "UNAUTHORIZED"
            assert payload["message"] == "missing_api_key"


def test_wrong_api_key_401_envelope(isolated_env, monkeypatch):
    with _auth_client(monkeypatch, "owner-key:default:owner") as client:
        resp = client.post(
            "/api/v1/search",
            json={"query": "hi"},
            headers={"X-API-Key": "definitely-wrong"},
        )
        assert resp.status_code == 401
        payload = resp.json()
        assert payload["code"] == "UNAUTHORIZED"
        assert payload["message"] == "invalid_api_key"


def test_global_key_not_in_registry_401(isolated_env, monkeypatch):
    """The global key alone is insufficient — it must appear in OPENDOC_API_KEYS."""
    with _auth_client(
        monkeypatch,
        "other-key:default:owner",
        api_key="global-secret",
    ) as client:
        resp = client.post(
            "/api/v1/search",
            json={"query": "hi"},
            headers={"X-API-Key": "global-secret"},
        )
        assert resp.status_code == 401
        assert resp.json()["message"] == "invalid_api_key"


def test_auth_401_request_id_echoed_from_header(isolated_env, monkeypatch):
    """Middleware-level 401 echoes ``x-request-id`` when the client sends one."""
    with _auth_client(monkeypatch, "owner-key:default:owner") as client:
        resp = client.post(
            "/api/v1/search",
            json={"query": "hi"},
            headers={"x-request-id": "depth-mw-rid"},
        )
        assert resp.status_code == 401
        assert resp.json()["request_id"] == "depth-mw-rid"


def test_viewer_role_matrix_on_mounted_routes(isolated_env, monkeypatch):
    """Viewer: reads OK, writes (index / classify / feedback) → 403."""
    from opendoc_ai.db import init_db

    init_db()
    _seed_bare_run(run_id="run_depth_v", doc_id="doc_depth_v")

    with _auth_client(monkeypatch, "view-key:default:viewer") as client:
        key = {"X-API-Key": "view-key"}

        assert (
            client.post(
                "/api/v1/runs/run_depth_v/questions",
                json={"question": "x?"},
                headers=key,
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/runs/run_depth_v/classifications", headers=key
            ).status_code
            == 200
        )
        assert _search(client, {"query": HELLO}, **key).status_code == 200
        assert (
            client.get("/api/v1/runs/run_depth_v/feedback", headers=key).status_code
            == 200
        )

        denied = [
            client.post("/api/v1/documents/doc_depth_v/index", headers=key),
            client.post("/api/v1/runs/run_depth_v/classify", headers=key),
            client.post(
                "/api/v1/runs/run_depth_v/feedback",
                json={"corrections": [{"field_name": "a", "new_value": "b"}]},
                headers=key,
            ),
        ]
        for resp in denied:
            _assert_envelope(resp, status=403, code="FORBIDDEN")
            assert resp.json()["message"] == "insufficient_permissions"


def test_reviewer_role_matrix_on_mounted_routes(isolated_env, monkeypatch):
    """Reviewer: feedback write OK; index / classify (documents:write) → 403."""
    from opendoc_ai.db import init_db

    init_db()
    _seed_bare_run(run_id="run_depth_r", doc_id="doc_depth_r")

    with _auth_client(monkeypatch, "rev-key:default:reviewer") as client:
        key = {"X-API-Key": "rev-key"}

        saved = client.post(
            "/api/v1/runs/run_depth_r/feedback",
            json={"corrections": [{"field_name": "a", "new_value": "b"}]},
            headers=key,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["saved"] == 1

        assert _search(client, {"query": HELLO}, **key).status_code == 200

        for resp in (
            client.post("/api/v1/documents/doc_depth_r/index", headers=key),
            client.post("/api/v1/runs/run_depth_r/classify", headers=key),
        ):
            _assert_envelope(resp, status=403, code="FORBIDDEN")
            assert resp.json()["message"] == "insufficient_permissions"


def test_owner_can_write_every_mounted_route(isolated_env, monkeypatch):
    """Owner has every permission the new routers demand."""
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    _seed_ready(run_id="run_depth_o", doc_id="doc_depth_o", text=HELLO)

    with _auth_client(monkeypatch, "own-key:default:owner") as client:
        key = {"X-API-Key": "own-key"}

        assert (
            client.post(
                "/api/v1/runs/run_depth_o/questions",
                json={"question": "Hello?"},
                headers=key,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/runs/run_depth_o/classify", headers=key
            ).status_code
            == 200
        )
        assert _index(client, "doc_depth_o", **key).status_code == 202
        assert _search(client, {"query": HELLO}, **key).status_code == 200
        saved = client.post(
            "/api/v1/runs/run_depth_o/feedback",
            json={"corrections": [{"field_name": "a", "new_value": "b"}]},
            headers=key,
        )
        assert saved.status_code == 200


# ---------------------------------------------------------------------------
# Workspace isolation on the mounted app
# ---------------------------------------------------------------------------


def test_cross_workspace_isolation_differential(isolated_env, monkeypatch):
    """QA routes 403 via ``require_workspace``; get_run-scoped routes 404.

    The routers intentionally differ (lookup-then-check vs scoped lookup);
    the mounted app must preserve both contracts.
    """
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    _seed_ready(run_id="run_ws_a", doc_id="doc_ws_a", workspace="ws_a")

    with _auth_client(
        monkeypatch, "key_a:ws_a:owner,key_b:ws_b:owner"
    ) as client:
        foreign = {"X-API-Key": "key_b"}

        # require_workspace paths → 403 FORBIDDEN / cross_tenant_access_denied
        for method, path, body in (
            (
                "POST",
                "/api/v1/runs/run_ws_a/questions",
                {"question": "x?"},
            ),
            ("GET", "/api/v1/runs/run_ws_a/classifications", None),
        ):
            resp = client.request(method, path, json=body, headers=foreign)
            _assert_envelope(
                resp, status=403, code="FORBIDDEN", message="cross_tenant_access_denied"
            )

        # get_run-scoped paths → 404 RUN_NOT_FOUND (resource not in principal ws)
        for method, path, body in (
            ("POST", "/api/v1/runs/run_ws_a/classify", None),
            ("GET", "/api/v1/runs/run_ws_a/feedback", None),
            (
                "POST",
                "/api/v1/runs/run_ws_a/feedback",
                {"corrections": [{"field_name": "a", "new_value": "b"}]},
            ),
        ):
            resp = client.request(method, path, json=body, headers=foreign)
            _assert_envelope(
                resp, status=404, code="RUN_NOT_FOUND", message="run_not_found"
            )

        # Document-scoped index → 404 DOCUMENT_NOT_FOUND
        resp = client.post("/api/v1/documents/doc_ws_a/index", headers=foreign)
        _assert_envelope(
            resp, status=404, code="DOCUMENT_NOT_FOUND", message="document_not_found"
        )

        # Owner still sees everything.
        owner = {"X-API-Key": "key_a"}
        assert (
            client.post(
                "/api/v1/runs/run_ws_a/questions",
                json={"question": "x?"},
                headers=owner,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/runs/run_ws_a/classify", headers=owner
            ).status_code
            == 200
        )


def test_spoofed_x_workspace_ignored_when_auth_enabled(isolated_env, monkeypatch):
    """With auth on, the client ``X-Workspace`` header never grants access."""
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    _seed_bare_run(run_id="run_spoof", doc_id="doc_spoof", workspace="ws_a")

    with _auth_client(
        monkeypatch, "key_a:ws_a:owner,key_b:ws_b:owner"
    ) as client:
        resp = client.post(
            "/api/v1/runs/run_spoof/questions",
            json={"question": "x?"},
            headers={"X-API-Key": "key_b", "X-Workspace": "ws_a"},
        )
        _assert_envelope(
            resp, status=403, code="FORBIDDEN", message="cross_tenant_access_denied"
        )


def test_search_isolation_via_api_keys(isolated_env, monkeypatch):
    """Indexed chunks in ws_a are invisible to a key bound to ws_b."""
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    doc_id = _seed_ready(
        run_id="run_iso", doc_id="doc_iso", workspace="ws_a", text=f"{HELLO} invoice"
    )

    with _auth_client(
        monkeypatch, "key_a:ws_a:owner,key_b:ws_b:owner"
    ) as client:
        owner = {"X-API-Key": "key_a"}
        assert _index(client, doc_id, **owner).status_code == 202

        owner_hits = _search(client, {"query": HELLO}, **owner)
        assert owner_hits.status_code == 200
        assert owner_hits.json()["hits"], "owner must see its own chunks"

        foreign = _search(client, {"query": HELLO}, **{"X-API-Key": "key_b"})
        assert foreign.status_code == 200
        assert foreign.json()["hits"] == [], "cross-workspace chunks must not leak"

        # Scoping a search onto the foreign document_id → 404, not partial data.
        scoped = _search(
            client,
            {"query": HELLO, "document_id": doc_id},
            **{"X-API-Key": "key_b"},
        )
        _assert_envelope(
            scoped, status=404, code="DOCUMENT_NOT_FOUND", message="document_not_found"
        )


def test_auth_disabled_x_workspace_scopes_search(isolated_env, client):
    """Without API keys the ``X-Workspace`` header still isolates tenants."""
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    doc_id = _seed_ready(
        run_id="run_hdr", doc_id="doc_hdr", workspace="ws_owner", text=f"{HELLO} terms"
    )

    assert _index(client, doc_id, workspace="ws_owner").status_code == 202

    owner = _search(client, {"query": HELLO}, workspace="ws_owner")
    assert owner.status_code == 200
    assert owner.json()["hits"]

    attacker = _search(client, {"query": HELLO}, workspace="ws_attacker")
    assert attacker.status_code == 200
    assert attacker.json()["hits"] == []


def test_unicode_workspace_name_scoped_via_api_key(isolated_env, monkeypatch):
    """Non-ASCII workspace names work end-to-end (bound via OPENDOC_API_KEYS).

    HTTP headers are latin-1 only, so the unicode workspace travels in the
    key registry (env), not in ``X-Workspace``.
    """
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    doc_id = _seed_ready(
        run_id="run_vnws",
        doc_id="doc_vnws",
        workspace="tiếng Việt",
        text=f"{VIET_TEXT} {HELLO}",
    )

    with _auth_client(
        monkeypatch, "vn-key:tiếng Việt:owner,en-key:tiếng Anh:owner"
    ) as client:
        owner = {"X-API-Key": "vn-key"}
        assert _index(client, doc_id, **owner).status_code == 202

        hits = _search(client, {"query": VIET_QUERY}, **owner)
        assert hits.status_code == 200
        assert hits.json()["hits"], "unicode workspace must see its own index"

        other = _search(client, {"query": VIET_QUERY}, **{"X-API-Key": "en-key"})
        assert other.status_code == 200
        assert other.json()["hits"] == []


# ---------------------------------------------------------------------------
# Empty inputs
# ---------------------------------------------------------------------------


def test_empty_classifications_list_shape(client, make_run):
    make_run(run_id="run_ec", doc_id="doc_ec", status="succeeded")
    resp = client.get("/api/v1/runs/run_ec/classifications")
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "total": 0}


def test_empty_feedback_list_shape(client, make_run):
    make_run(run_id="run_ef", doc_id="doc_ef", status="succeeded")
    resp = client.get("/api/v1/runs/run_ef/feedback")
    assert resp.status_code == 200
    assert resp.json() == {"corrections": []}


def test_search_before_index_returns_empty_hits(client):
    _seed_ready(run_id="run_ei", doc_id="doc_ei", text=HELLO)
    resp = _search(client, {"query": HELLO})
    assert resp.status_code == 200
    assert resp.json() == {"hits": []}


def test_index_succeeded_run_without_artifact_returns_zero(client, make_run):
    """Succeeded run but no canonical object → 202 with 0 chunks, not 500."""
    make_run(run_id="run_ez", doc_id="doc_ez", status="succeeded")
    resp = _index(client, "doc_ez")
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"indexed_chunks": 0}


def test_search_document_id_empty_string_404(client):
    """``document_id: ""`` is present-but-invalid → 404, not an unfiltered dump."""
    _seed_ready(run_id="run_ed", doc_id="doc_ed", text=HELLO)
    resp = _search(client, {"query": HELLO, "document_id": ""})
    _assert_envelope(
        resp, status=404, code="DOCUMENT_NOT_FOUND", message="document_not_found"
    )


def test_question_whitespace_only_vs_empty_distinct_codes(client):
    """Empty string fails pydantic (VALIDATION_ERROR); blank fails the handler (INVALID_INPUT)."""
    empty = client.post("/api/v1/runs/run_x/questions", json={"question": ""})
    assert empty.status_code == 422
    assert empty.json()["code"] == "VALIDATION_ERROR"

    blank = client.post(
        "/api/v1/runs/run_x/questions", json={"question": "\t\n  "}
    )
    assert blank.status_code == 422
    assert blank.json()["code"] == "INVALID_INPUT"
    assert blank.json()["message"] == "question_invalid"


# ---------------------------------------------------------------------------
# Unicode / Vietnamese through the mounted app
# ---------------------------------------------------------------------------


def test_vietnamese_search_roundtrip_via_mounted_app(client):
    doc_id = _seed_ready(
        run_id="run_vn_s", doc_id="doc_vn_s", text=f"{VIET_TEXT} {HELLO}"
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": VIET_QUERY})
    assert resp.status_code == 200, resp.text
    hits = resp.json()["hits"]
    assert hits, "Vietnamese query must match the indexed Vietnamese chunk"
    assert any("Hóa đơn" in hit["text"] for hit in hits)


def test_nfd_query_matches_nfc_indexed_content(client):
    """Diacritic folding: NFD query finds NFC-indexed text (RAG tokenize)."""
    doc_id = _seed_ready(run_id="run_vn_nfd", doc_id="doc_vn_nfd", text=VIET_TEXT)
    assert _index(client, doc_id).status_code == 202

    nfd_query = unicodedata.normalize("NFD", VIET_QUERY)
    assert nfd_query != unicodedata.normalize("NFC", VIET_QUERY)  # sanity

    resp = _search(client, {"query": nfd_query})
    assert resp.status_code == 200, resp.text
    assert resp.json()["hits"], "NFD query must match NFC content after folding"


def test_vietnamese_question_returns_vietnamese_evidence(client):
    _seed_ready(run_id="run_vn_q", doc_id="doc_vn_q", text=VIET_TEXT)
    resp = client.post(
        "/api/v1/runs/run_vn_q/questions",
        json={"question": VIET_QUESTION},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "extractive"
    assert body["model"] is None
    assert body["evidence"], "Vietnamese question must retrieve the element"
    assert "Hóa đơn" in body["evidence"][0]["text"]
    assert body["evidence"][0]["page"] == 1


def test_emoji_question_does_not_crash(client):
    _seed_ready(run_id="run_vn_e", doc_id="doc_vn_e", text=VIET_TEXT)
    resp = client.post(
        "/api/v1/runs/run_vn_e/questions",
        json={"question": "🧾 hóa đơn số mấy? 🚀"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] in ("extractive", "llm")
    assert isinstance(body["evidence"], list)


def test_vietnamese_feedback_roundtrip_preserves_text(client, make_run):
    make_run(run_id="run_vn_f", doc_id="doc_vn_f", status="succeeded")
    url = "/api/v1/runs/run_vn_f/feedback"

    field_name = "số_hóa_đơn"
    new_value = "Một triệu đồng Việt Nam (Đà Nẵng)"
    saved = client.post(
        url,
        json={
            "corrections": [
                {"field_name": field_name, "old_value": "cũ", "new_value": new_value}
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved"] == 1

    listed = client.get(url)
    assert listed.status_code == 200
    items = listed.json()["corrections"]
    assert len(items) == 1
    assert items[0]["field_name"] == field_name
    assert items[0]["old_value"] == "cũ"
    assert items[0]["new_value"] == new_value


def test_unicode_in_unknown_run_id_still_404_envelope(client):
    """Unicode path params must 404 cleanly, never 500."""
    run_id = "run_không_tồn_tại_🚀"
    resp = client.post(
        f"/api/v1/runs/{run_id}/questions", json={"question": "x?"}
    )
    _assert_envelope(resp, status=404, code="RUN_NOT_FOUND", message="run_not_found")


# ---------------------------------------------------------------------------
# Feature-flag off path (OPENDOC_LLM_PROVIDER unset / incomplete)
# ---------------------------------------------------------------------------


def test_questions_extractive_when_provider_unset(client, monkeypatch, isolated_env):
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    _clear_settings_cache()
    _seed_ready(run_id="run_ff1", doc_id="doc_ff1", text=VIET_TEXT)

    resp = client.post(
        "/api/v1/runs/run_ff1/questions",
        json={"question": VIET_QUESTION},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "extractive"
    assert body["model"] is None
    assert body["evidence"], "retrieval must work offline"


def test_provider_set_but_incomplete_config_still_extractive(
    client, monkeypatch, isolated_env
):
    """Provider present but base/key/model missing → LlmConfigError → extractive.

    Exercises the config-error no-op path: ``LlmClient.from_env`` raises
    before any network connection, and QA degrades to the offline answer.
    """
    monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "openai")
    for var in (
        "OPENDOC_LLM_BASE_URL",
        "OPENDOC_LLM_API_KEY",
        "OPENDOC_LLM_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    _clear_settings_cache()
    _seed_ready(run_id="run_ff2", doc_id="doc_ff2", text=VIET_TEXT)

    resp = client.post(
        "/api/v1/runs/run_ff2/questions",
        json={"question": VIET_QUESTION},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "extractive"
    assert body["model"] is None
    assert body["evidence"]


def test_whitespace_provider_treated_as_off(client, monkeypatch, isolated_env):
    monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "   ")
    _clear_settings_cache()
    _seed_ready(run_id="run_ff3", doc_id="doc_ff3", text=VIET_TEXT)

    resp = client.post(
        "/api/v1/runs/run_ff3/questions",
        json={"question": VIET_QUESTION},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "extractive"
    assert body["model"] is None


def test_classify_rules_method_with_incomplete_llm_config(
    client, monkeypatch, isolated_env
):
    """Classify stays on the rules path when LLM config is incomplete."""
    monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "openai")
    for var in (
        "OPENDOC_LLM_BASE_URL",
        "OPENDOC_LLM_API_KEY",
        "OPENDOC_LLM_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    _clear_settings_cache()
    _seed_ready(run_id="run_ff4", doc_id="doc_ff4", text=VIET_TEXT)

    resp = client.post("/api/v1/runs/run_ff4/classify")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "rules"
    assert body["doc_type"] in {
        "invoice",
        "receipt",
        "contract",
        "report",
        "form",
        "id_card",
        "other",
    }


def test_all_new_routes_stay_offline_without_llm_env(client, monkeypatch, isolated_env):
    """Every WIRE-2 route answers without ``OPENDOC_LLM_PROVIDER`` (no network)."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    _clear_settings_cache()
    init_db = __import__("opendoc_ai.db", fromlist=["init_db"]).init_db
    init_db()
    doc_id = _seed_ready(run_id="run_ff5", doc_id="doc_ff5", text=f"{HELLO} {VIET_TEXT}")

    assert _index(client, doc_id).status_code == 202
    assert _search(client, {"query": HELLO}).status_code == 200

    asked = client.post(
        "/api/v1/runs/run_ff5/questions",
        json={"question": VIET_QUESTION},
    )
    assert asked.status_code == 200
    assert asked.json()["method"] == "extractive"

    assert client.post("/api/v1/runs/run_ff5/classify").status_code == 200
    assert (
        client.get("/api/v1/runs/run_ff5/classifications").status_code == 200
    )

    saved = client.post(
        "/api/v1/runs/run_ff5/feedback",
        json={"corrections": [{"field_name": "a", "new_value": "b"}]},
    )
    assert saved.status_code == 200
    assert client.get("/api/v1/runs/run_ff5/feedback").status_code == 200


# ---------------------------------------------------------------------------
# CORS preflight must not be blocked by API-key auth
# ---------------------------------------------------------------------------


def test_cors_preflight_not_blocked_by_api_key(isolated_env, monkeypatch):
    """CORS is outermost: preflight OPTIONS never carries X-API-Key → no 401."""
    with _auth_client(monkeypatch, "owner-key:default:owner") as client:
        resp = client.options(
            "/api/v1/search",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-api-key",
            },
        )
        assert resp.status_code != 401, resp.text
        assert resp.headers.get("access-control-allow-origin") == (
            "http://localhost:3000"
        )
