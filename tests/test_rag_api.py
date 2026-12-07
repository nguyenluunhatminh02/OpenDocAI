"""Tests for the RAG search / index API (Phase 3.6 part 2).

Covers ``python/opendoc_ai/api/rag_routes.py``:

- index → search roundtrip on a fixture PDF run's canonical artifact
- cross-workspace isolation (index + search)
- query-injection payloads must not crash
- ``top_k`` capped at ``settings.rag_top_k``

The router is mounted on a standalone FastAPI app (never on the shared
``api.app`` singleton) so OpenAPI/route assertions elsewhere in the suite
are unaffected. The real exception handlers from ``api.app`` are reused so
the error envelope (``code``/``message``/``request_id``/``details``) is the
production one.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"

# Distinctive phrases from tests/fixtures/simple.pdf (make_fixtures.py).
HELLO = "Hello OpenDoc"
SECOND = "Second paragraph line."


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(isolated_env):
    """Standalone app with only the RAG router + production error handlers."""
    from opendoc_ai.api import app as app_module
    from opendoc_ai.api.rag_routes import router

    test_app = FastAPI()
    test_app.include_router(router)
    test_app.add_exception_handler(HTTPException, app_module.http_exception_handler)
    test_app.add_exception_handler(
        RequestValidationError, app_module.validation_exception_handler
    )

    from opendoc_ai.db import init_db

    init_db()

    with TestClient(test_app) as c:
        yield c


def _enable_auth(monkeypatch, keys: str) -> None:
    monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
    monkeypatch.setenv("OPENDOC_API_KEYS", keys)


def _seed_canonical_artifact(
    *,
    run_id: str,
    doc_id: str,
    workspace: str = "default",
    text: str = f"{HELLO} {SECOND}",
) -> str:
    """Insert a succeeded document/run and store its canonical_document.

    Returns the document id. Mirrors the worker's artifact layout:
    object key ``runs/{run_id}/canonical_document`` + an ``artifacts`` row.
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
            source_name="simple.pdf",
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
                display_name="simple.pdf",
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
# Router contract (standalone module, not duplicated into app.py)
# ---------------------------------------------------------------------------


def test_router_declares_expected_paths():
    from opendoc_ai.api.rag_routes import router

    paths = {route.path for route in router.routes}
    assert "/api/v1/search" in paths
    assert "/api/v1/documents/{document_id}/index" in paths
    methods = {(route.path, m) for route in router.routes for m in route.methods}
    assert ("/api/v1/search", "POST") in methods
    assert ("/api/v1/documents/{document_id}/index", "POST") in methods


def test_router_does_not_touch_shared_app():
    """rag_routes must not import/mutate the api.app singleton."""
    import ast

    import opendoc_ai.api.rag_routes as rag_routes

    tree = ast.parse(Path(rag_routes.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "opendoc_ai.api.app" not in imported
    # No include_router(...) calls in executable code (docstring examples ok).
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "include_router"
    ]
    assert not calls


# ---------------------------------------------------------------------------
# Index → search roundtrip
# ---------------------------------------------------------------------------


def test_index_then_search_roundtrip(client):
    doc_id = _seed_canonical_artifact(run_id="run_rag_rt", doc_id="doc_rag_rt")

    indexed = _index(client, doc_id)
    assert indexed.status_code == 202, indexed.text
    body = indexed.json()
    assert body["indexed_chunks"] >= 1
    assert isinstance(body["indexed_chunks"], int)

    found = _search(client, {"query": HELLO})
    assert found.status_code == 200, found.text
    hits = found.json()["hits"]
    assert hits, "expected at least one hit after indexing"

    top = hits[0]
    assert top["document_id"] == doc_id
    assert top["run_id"] == "run_rag_rt"
    assert top["page"] == 1
    assert isinstance(top["element_ids"], list) and top["element_ids"]
    assert HELLO in top["text"] or SECOND in top["text"]
    assert isinstance(top["score"], (int, float))
    assert top["score"] > 0.0


def test_index_replaces_previous_chunks(client):
    doc_id = _seed_canonical_artifact(run_id="run_rag_re", doc_id="doc_rag_re")

    first = _index(client, doc_id)
    assert first.status_code == 202
    n1 = first.json()["indexed_chunks"]

    second = _index(client, doc_id)
    assert second.status_code == 202
    n2 = second.json()["indexed_chunks"]
    # Re-index replaces, so the count must not double.
    assert n2 == n1

    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session)
        rows = list(
            session.query(RagChunk)
            .filter(
                RagChunk.workspace_id == ws.id,
                RagChunk.document_id == doc_id,
            )
            .all()
        )
    assert len(rows) == n2


def test_search_before_index_returns_empty(client):
    _seed_canonical_artifact(run_id="run_rag_empty", doc_id="doc_rag_empty")
    # Never indexed → no chunks.
    resp = _search(client, {"query": HELLO})
    assert resp.status_code == 200
    assert resp.json()["hits"] == []


def test_index_unknown_document_404(client):
    resp = _index(client, "doc_does_not_exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "DOCUMENT_NOT_FOUND"
    assert body["message"] == "document_not_found"
    assert body["request_id"]
    assert "details" in body


def test_index_without_completed_runs_zero_chunks(client, make_run):
    run_id = make_run(run_id="run_rag_q", doc_id="doc_rag_q", status="queued")
    assert run_id
    resp = _index(client, "doc_rag_q")
    assert resp.status_code == 202
    assert resp.json()["indexed_chunks"] == 0


# ---------------------------------------------------------------------------
# Workspace isolation
# ---------------------------------------------------------------------------


def test_index_cross_workspace_denied(client):
    doc_id = _seed_canonical_artifact(
        run_id="run_rag_xw", doc_id="doc_rag_xw", workspace="ws_owner"
    )

    # Another workspace must not see the document.
    resp = _index(client, doc_id, workspace="ws_attacker")
    assert resp.status_code == 404
    assert resp.json()["code"] == "DOCUMENT_NOT_FOUND"

    # Owner still can.
    ok = _index(client, doc_id, workspace="ws_owner")
    assert ok.status_code == 202


def test_search_cross_workspace_isolated(client):
    doc_id = _seed_canonical_artifact(
        run_id="run_rag_xs", doc_id="doc_rag_xs", workspace="ws_owner"
    )
    assert _index(client, doc_id, workspace="ws_owner").status_code == 202

    # Attacker workspace has no chunks of its own → empty hits, no leak.
    resp = _search(client, {"query": HELLO}, workspace="ws_attacker")
    assert resp.status_code == 200
    assert resp.json()["hits"] == []

    # Attacker cannot scope a search onto the owner's document id either.
    scoped = _search(
        client, {"query": HELLO, "document_id": doc_id}, workspace="ws_attacker"
    )
    assert scoped.status_code == 404
    assert scoped.json()["code"] == "DOCUMENT_NOT_FOUND"

    # Owner sees the hit.
    owner = _search(client, {"query": HELLO}, workspace="ws_owner")
    assert owner.status_code == 200
    assert owner.json()["hits"]


def test_search_document_filter_only_returns_that_document(client):
    a = _seed_canonical_artifact(
        run_id="run_rag_fa", doc_id="doc_rag_fa", text=f"{HELLO} invoice number"
    )
    b = _seed_canonical_artifact(
        run_id="run_rag_fb", doc_id="doc_rag_fb", text=f"{SECOND} payment terms"
    )
    assert _index(client, a).status_code == 202
    assert _index(client, b).status_code == 202

    resp = _search(client, {"query": HELLO, "document_id": a})
    assert resp.status_code == 200
    hits = resp.json()["hits"]
    assert hits
    assert all(h["document_id"] == a for h in hits)

    missing = _search(client, {"query": HELLO, "document_id": "doc_nope"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "DOCUMENT_NOT_FOUND"


# ---------------------------------------------------------------------------
# Query injection / hostile input
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "evil_query",
    [
        "'; DROP TABLE rag_chunks;--",
        '" OR 1=1 --',
        "1 UNION SELECT * FROM documents",
        "<script>alert('xss')</script>",
        "{{7*7}} ${7*7} <% %>",
        "\x00\x01\x02 binary junk",
        "a" * 4000,  # near the max_length bound
        "   ",  # whitespace-only (rejected by validator, must not 500)
    ],
)
def test_query_injection_no_crash(client, evil_query):
    doc_id = _seed_canonical_artifact(run_id="run_rag_inj", doc_id="doc_rag_inj")
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": evil_query})
    # Either a clean 200 (possibly empty hits) or a 422 envelope — never 5xx.
    assert resp.status_code in (200, 422), resp.text
    if resp.status_code == 200:
        body = resp.json()
        assert "hits" in body
        assert isinstance(body["hits"], list)
        for hit in body["hits"]:
            assert set(hit) >= {
                "document_id",
                "run_id",
                "page",
                "element_ids",
                "text",
                "score",
            }
    else:
        assert resp.json()["code"] == "VALIDATION_ERROR"


def test_whitespace_query_422(client):
    resp = _search(client, {"query": "   "})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"]


def test_missing_query_422(client):
    resp = _search(client, {})
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# top_k cap
# ---------------------------------------------------------------------------


def test_top_k_capped_at_settings_rag_top_k(client, monkeypatch):
    """A huge top_k must be clamped to settings.rag_top_k (default 5)."""
    from opendoc_ai.config import get_settings

    # Seed enough distinct chunks that an uncapped top_k would return more.
    doc_id = _seed_canonical_artifact(
        run_id="run_rag_tk",
        doc_id="doc_rag_tk",
        text=" ".join(f"topic{j} unique{j} phrase" for j in range(12)),
    )
    assert _index(client, doc_id).status_code == 202

    cap = get_settings().rag_top_k
    assert cap >= 1

    resp = _search(client, {"query": "topic unique phrase", "top_k": 10_000})
    assert resp.status_code == 200, resp.text
    hits = resp.json()["hits"]
    assert len(hits) <= cap
    # Scores must be non-increasing.
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_top_k_default_is_settings_rag_top_k(client):
    from opendoc_ai.config import get_settings

    doc_id = _seed_canonical_artifact(
        run_id="run_rag_tkd",
        doc_id="doc_rag_tkd",
        text=" ".join(f"token{i} shared word" for i in range(12)),
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "shared word"})
    assert resp.status_code == 200
    assert len(resp.json()["hits"]) <= get_settings().rag_top_k


def test_top_k_below_one_422(client):
    resp = _search(client, {"query": HELLO, "top_k": 0})
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Authorization (documents:read for search, documents:write for index)
# ---------------------------------------------------------------------------


def test_search_denied_without_documents_read(client, monkeypatch):
    _seed_canonical_artifact(run_id="run_rag_ar", doc_id="doc_rag_ar")
    # viewer has documents:read — use an unknown role to force denial.
    _enable_auth(monkeypatch, "weird-key:default:not_a_role")
    resp = _search(
        client, {"query": HELLO}, workspace="default", **{"X-API-Key": "weird-key"}
    )
    # resolve_workspace rejects unknown roles; check() also denies.
    assert resp.status_code in (401, 403)
    assert resp.json()["code"] in ("UNAUTHORIZED", "FORBIDDEN")


def test_index_denied_for_viewer(client, monkeypatch):
    doc_id = _seed_canonical_artifact(run_id="run_rag_aw", doc_id="doc_rag_aw")
    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = _index(client, doc_id, **{"X-API-Key": "viewer-key"})
    # viewer lacks documents:write
    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "FORBIDDEN"
    assert body["message"] == "insufficient_permissions"
    assert body["request_id"]


def test_search_allowed_for_viewer(client, monkeypatch):
    doc_id = _seed_canonical_artifact(run_id="run_rag_av", doc_id="doc_rag_av")
    assert _index(client, doc_id).status_code == 202

    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = _search(client, {"query": HELLO}, **{"X-API-Key": "viewer-key"})
    assert resp.status_code == 200
    assert resp.json()["hits"]


def test_missing_api_key_when_auth_enabled(client, monkeypatch):
    _enable_auth(monkeypatch, "owner-key:default:owner")
    resp = _search(client, {"query": HELLO})
    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHORIZED"


def test_search_unknown_role_key_rejected(client, monkeypatch):
    """A key bound to an unknown role is rejected at resolve (401)."""
    _enable_auth(monkeypatch, "bad-role:default:not_a_role")
    resp = _search(client, {"query": HELLO}, **{"X-API-Key": "bad-role"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHORIZED"


# ---------------------------------------------------------------------------
# Offline safety (feature flag)
# ---------------------------------------------------------------------------


def test_no_llm_network_paths_in_router():
    """RAG routes must not depend on OPENDOC_LLM_PROVIDER / network."""
    import opendoc_ai.api.rag_routes as rag_routes

    source = Path(rag_routes.__file__).read_text(encoding="utf-8")
    assert "OPENDOC_LLM_PROVIDER" not in source
    assert "httpx" not in source
    assert "openai" not in source.lower()


def test_search_works_with_llm_provider_unset(client, monkeypatch):
    """Default suite stays green with OPENDOC_LLM_PROVIDER unset."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    doc_id = _seed_canonical_artifact(run_id="run_rag_off", doc_id="doc_rag_off")
    assert _index(client, doc_id).status_code == 202
    resp = _search(client, {"query": HELLO})
    assert resp.status_code == 200
    assert resp.json()["hits"]
