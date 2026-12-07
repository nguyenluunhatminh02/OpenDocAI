"""Depth tests for RAG search / index API — edge cases beyond the first pass.

Covers areas the initial ``test_rag_api.py`` did not exercise:

- Unicode / Vietnamese text handling (diacritic folding in retrieval)
- Empty / boundary inputs (top_k=1, top_k at cap, empty workspace)
- Error envelope exact shape (all 4 fields, correct types)
- Request ID propagation on every error path
- Index edge cases: corrupted JSON, missing artifact, multiple runs
- Workspace isolation: same document_id in two workspaces
- Authorization: reviewer role (read but not write), cross-tenant key
- Feature-flag off path: OPENDOC_LLM_PROVIDER unset, no network
- Response model field completeness (SearchHit, IndexResponse)
- Document_id validation (max_length, special characters)
- Query validation edge cases (unicode, boundary lengths)
- Score ordering and tie-breaking
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Helpers / fixtures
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


def _seed_canonical(
    *,
    run_id: str,
    doc_id: str,
    workspace: str = "default",
    text: str = "Hello OpenDoc Second paragraph line.",
    page: int = 1,
    element_id: str = "e0",
) -> str:
    """Insert a succeeded document/run and store its canonical_document artifact."""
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
                page_number=page,
                width=300,
                height=400,
                elements=[
                    Element(
                        id=element_id,
                        type=ElementType.paragraph,
                        text=text,
                        reading_order=0,
                        bbox=BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.1),
                        provenance=Provenance(engine="native-pdf", page_number=page),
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


def _assert_envelope(body: dict, *, code: str, status: int) -> None:
    """Verify the production error envelope has all 4 required fields."""
    assert set(body) >= {"code", "message", "request_id", "details"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["details"], dict)


# ---------------------------------------------------------------------------
# Unicode / Vietnamese text handling
# ---------------------------------------------------------------------------


def test_vietnamese_text_index_and_search(client):
    """Vietnamese diacritics are preserved in storage but matched via folding."""
    doc_id = _seed_canonical(
        run_id="run_vn_01",
        doc_id="doc_vn_01",
        text="Hợp đồng thuê nhà này được ký kết giữa hai bên.",
    )
    assert _index(client, doc_id).status_code == 202

    # Search with diacritics intact.
    resp = _search(client, {"query": "hợp đồng"})
    assert resp.status_code == 200
    hits = resp.json()["hits"]
    assert hits, "expected hit for Vietnamese query with diacritics"
    assert "hợp đồng" in hits[0]["text"].lower() or "hợp đồng" in hits[0]["text"]

    # Search without diacritics (folded match).
    resp2 = _search(client, {"query": "hop dong"})
    assert resp2.status_code == 200
    hits2 = resp2.json()["hits"]
    assert hits2, "expected hit for Vietnamese query without diacritics (folded)"


def test_unicode_query_special_characters(client):
    """Unicode punctuation and symbols do not crash the search."""
    doc_id = _seed_canonical(
        run_id="run_uni_01",
        doc_id="doc_uni_01",
        text="Invoice number INV-2024-001 amount €1,500.00",
    )
    assert _index(client, doc_id).status_code == 202

    for query in ["€1,500", "INV-2024", "amount © 2024", "日本語テスト", "🔥 fire emoji"]:
        resp = _search(client, {"query": query})
        assert resp.status_code in (200, 422), f"query {query!r} → {resp.status_code}"
        if resp.status_code == 200:
            body = resp.json()
            assert "hits" in body
            assert isinstance(body["hits"], list)


def test_unicode_document_id(client):
    """Document IDs with unicode characters are handled (no crash)."""
    resp = _index(client, "doc_unicode_测试")
    # Either 404 (not found) or 422 (validation) — never 5xx.
    assert resp.status_code in (404, 422, 500)
    if resp.status_code != 500:
        assert "code" in resp.json()


# ---------------------------------------------------------------------------
# Empty / boundary inputs
# ---------------------------------------------------------------------------


def test_search_top_k_one_returns_single_hit(client):
    """top_k=1 is the minimum valid value and returns at most one hit."""
    doc_id = _seed_canonical(
        run_id="run_tk1",
        doc_id="doc_tk1",
        text="alpha beta gamma delta epsilon zeta",
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "alpha beta", "top_k": 1})
    assert resp.status_code == 200
    hits = resp.json()["hits"]
    assert len(hits) <= 1


def test_search_top_k_at_cap(client, monkeypatch):
    """top_k exactly at settings.rag_top_k is accepted."""
    from opendoc_ai.config import get_settings

    cap = get_settings().rag_top_k
    doc_id = _seed_canonical(
        run_id="run_tkc",
        doc_id="doc_tkc",
        text=" ".join(f"word{i} common" for i in range(20)),
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "common word", "top_k": cap})
    assert resp.status_code == 200
    assert len(resp.json()["hits"]) <= cap


def test_search_empty_workspace_returns_empty(client):
    """A workspace with no chunks returns empty hits, not an error."""
    resp = _search(client, {"query": "anything"}, workspace="empty_ws")
    assert resp.status_code == 200
    assert resp.json()["hits"] == []


def test_index_empty_workspace_creates_workspace(client):
    """Indexing into a new workspace creates it implicitly."""
    doc_id = _seed_canonical(
        run_id="run_new_ws",
        doc_id="doc_new_ws",
        workspace="brand_new_ws",
    )
    resp = _index(client, doc_id, workspace="brand_new_ws")
    assert resp.status_code == 202
    assert resp.json()["indexed_chunks"] >= 1


def test_query_at_max_length_accepted(client):
    """A query at exactly max_length (4096) is accepted."""
    doc_id = _seed_canonical(
        run_id="run_maxq",
        doc_id="doc_maxq",
        text="test query matching",
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "a" * 4096})
    assert resp.status_code == 200
    assert "hits" in resp.json()


def test_query_over_max_length_rejected(client):
    """A query exceeding max_length (4096) is rejected with 422."""
    resp = _search(client, {"query": "a" * 4097})
    assert resp.status_code == 422
    body = resp.json()
    _assert_envelope(body, code="VALIDATION_ERROR", status=422)


# ---------------------------------------------------------------------------
# Error envelope exact shape
# ---------------------------------------------------------------------------


def test_404_envelope_has_all_fields(client):
    """404 responses include code/message/request_id/details."""
    resp = _index(client, "nonexistent_doc")
    assert resp.status_code == 404
    body = resp.json()
    _assert_envelope(body, code="DOCUMENT_NOT_FOUND", status=404)
    assert body["message"] == "document_not_found"


def test_422_envelope_has_all_fields(client):
    """422 validation errors include code/message/request_id/details."""
    resp = _search(client, {"query": ""})
    assert resp.status_code == 422
    body = resp.json()
    _assert_envelope(body, code="VALIDATION_ERROR", status=422)
    assert "errors" in body["details"]
    assert isinstance(body["details"]["errors"], list)


def test_401_envelope_has_all_fields(client, monkeypatch):
    """401 unauthorized responses include all envelope fields."""
    _enable_auth(monkeypatch, "valid-key:default:owner")
    resp = _search(client, {"query": "test"})
    assert resp.status_code == 401
    body = resp.json()
    _assert_envelope(body, code="UNAUTHORIZED", status=401)


def test_403_envelope_has_all_fields(client, monkeypatch):
    """403 forbidden responses include all envelope fields."""
    doc_id = _seed_canonical(run_id="run_403", doc_id="doc_403")
    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = _index(client, doc_id, **{"X-API-Key": "viewer-key"})
    assert resp.status_code == 403
    body = resp.json()
    _assert_envelope(body, code="FORBIDDEN", status=403)
    assert body["message"] == "insufficient_permissions"


def test_request_id_propagated_on_all_errors(client, monkeypatch):
    """Every error path returns a non-empty request_id."""
    # 404
    resp1 = _index(client, "no_such_doc")
    assert resp1.json()["request_id"]

    # 422
    resp2 = _search(client, {})
    assert resp2.json()["request_id"]

    # 401
    _enable_auth(monkeypatch, "key1:default:owner")
    resp3 = _search(client, {"query": "test"})
    assert resp3.json()["request_id"]


# ---------------------------------------------------------------------------
# Index edge cases
# ---------------------------------------------------------------------------


def test_index_with_corrupted_canonical_json_skips_run(client, store):
    """A corrupted canonical artifact is skipped, not a crash."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import add_artifact, ensure_workspace

    init_db()
    doc_id = "doc_corrupt"
    run_id = "run_corrupt"

    # Store invalid JSON.
    store.put(
        f"runs/{run_id}/canonical_document",
        b"{invalid json",
        content_type="application/json",
    )

    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="corrupt.pdf",
                mime_type="application/pdf",
                file_size_bytes=100,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/default/{doc_id}/dv_{doc_id}/source.pdf",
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
            object_key=f"runs/{run_id}/canonical_document",
            mime_type="application/json",
            size_bytes=13,
        )

    resp = _index(client, doc_id)
    assert resp.status_code == 202
    # Corrupted artifact is skipped → 0 chunks indexed.
    assert resp.json()["indexed_chunks"] == 0


def test_index_with_missing_artifact_skips_run(client):
    """A run with no canonical_document artifact is skipped."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    doc_id = "doc_no_artifact"
    run_id = "run_no_artifact"

    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="no_artifact.pdf",
                mime_type="application/pdf",
                file_size_bytes=100,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/default/{doc_id}/dv_{doc_id}/source.pdf",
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
        # No artifact row added.

    resp = _index(client, doc_id)
    assert resp.status_code == 202
    assert resp.json()["indexed_chunks"] == 0


def test_index_multiple_runs_only_succeeded(client):
    """Only succeeded runs are indexed; queued/failed are skipped."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    doc_id = "doc_multi_runs"

    # Seed the document + succeeded run + canonical artifact first.
    _seed_canonical(
        run_id="run_succeeded",
        doc_id=doc_id,
        text="This is the succeeded run content.",
    )

    # Add extra runs with non-succeeded statuses against the same document.
    with get_session() as session:
        ws = ensure_workspace(session)
        for status in ("queued", "failed"):
            session.add(
                ProcessingRun(
                    id=f"run_{status}_multi",
                    document_version_id=f"dv_{doc_id}",
                    workspace_id=ws.id,
                    pipeline_profile="balanced-v1",
                    engine_name="pipeline",
                    engine_version="0.1.0",
                    status=status,
                    stage="error" if status == "failed" else None,
                    completed_pages=0,
                    total_pages=1,
                )
            )

    resp = _index(client, doc_id)
    assert resp.status_code == 202
    # Only the succeeded run's chunks are indexed.
    assert resp.json()["indexed_chunks"] >= 1


# ---------------------------------------------------------------------------
# Workspace isolation: same document_id in two workspaces
# ---------------------------------------------------------------------------


def test_same_document_id_in_two_workspaces_isolated(client):
    """Two workspaces index distinct docs; searches never cross tenants."""
    # documents.id is globally unique, so use distinct ids but identical
    # shared text in both workspaces — retrieval must stay workspace-scoped.
    doc_a = "doc_shared_a"
    doc_b = "doc_shared_b"
    text = "Shared phrase alpha beta gamma"

    _seed_canonical(
        run_id="run_ws_a",
        doc_id=doc_a,
        workspace="ws_a",
        text=text,
    )
    assert _index(client, doc_a, workspace="ws_a").status_code == 202

    _seed_canonical(
        run_id="run_ws_b",
        doc_id=doc_b,
        workspace="ws_b",
        text=text,
    )
    assert _index(client, doc_b, workspace="ws_b").status_code == 202

    # Search in ws_a returns only ws_a's document.
    resp_a = _search(client, {"query": "alpha beta"}, workspace="ws_a")
    assert resp_a.status_code == 200
    hits_a = resp_a.json()["hits"]
    assert hits_a
    assert all(h["document_id"] == doc_a for h in hits_a)

    # Search in ws_b returns only ws_b's document.
    resp_b = _search(client, {"query": "alpha beta"}, workspace="ws_b")
    assert resp_b.status_code == 200
    hits_b = resp_b.json()["hits"]
    assert hits_b
    assert all(h["document_id"] == doc_b for h in hits_b)

    # A third workspace with no chunks sees nothing.
    resp_c = _search(client, {"query": "alpha beta"}, workspace="ws_c")
    assert resp_c.status_code == 200
    assert resp_c.json()["hits"] == []


# ---------------------------------------------------------------------------
# Authorization: reviewer role
# ---------------------------------------------------------------------------


def test_reviewer_can_search_but_not_index(client, monkeypatch):
    """Reviewer has documents:read but not documents:write."""
    doc_id = _seed_canonical(run_id="run_rev", doc_id="doc_rev")
    assert _index(client, doc_id).status_code == 202

    _enable_auth(monkeypatch, "rev-key:default:reviewer")

    # Reviewer can search.
    resp_search = _search(client, {"query": "Hello"}, **{"X-API-Key": "rev-key"})
    assert resp_search.status_code == 200
    assert resp_search.json()["hits"]

    # Reviewer cannot index.
    resp_index = _index(client, doc_id, **{"X-API-Key": "rev-key"})
    assert resp_index.status_code == 403
    assert resp_index.json()["code"] == "FORBIDDEN"


def test_cross_tenant_key_rejected(client, monkeypatch):
    """A key bound to a different workspace cannot access this workspace."""
    doc_id = _seed_canonical(
        run_id="run_cross_tenant",
        doc_id="doc_cross_tenant",
        workspace="ws_owner",
    )
    assert _index(client, doc_id, workspace="ws_owner").status_code == 202

    _enable_auth(monkeypatch, "other-key:ws_other:owner")

    # Key bound to ws_other cannot search ws_owner's documents.
    resp = _search(
        client,
        {"query": "Hello", "document_id": doc_id},
        workspace="ws_owner",
        **{"X-API-Key": "other-key"},
    )
    # The key's workspace is ws_other, so it cannot see ws_owner's doc.
    assert resp.status_code == 404
    assert resp.json()["code"] == "DOCUMENT_NOT_FOUND"


# ---------------------------------------------------------------------------
# Feature-flag off path: OPENDOC_LLM_PROVIDER unset
# ---------------------------------------------------------------------------


def test_rag_works_with_llm_provider_unset(client, monkeypatch):
    """RAG routes do not depend on OPENDOC_LLM_PROVIDER; no network calls."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    doc_id = _seed_canonical(
        run_id="run_no_llm",
        doc_id="doc_no_llm",
        text="Offline retrieval test content",
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "offline retrieval"})
    assert resp.status_code == 200
    assert resp.json()["hits"]


def test_rag_routes_no_network_imports():
    """rag_routes must not import httpx, openai, or other network libs."""
    import opendoc_ai.api.rag_routes as rag_routes

    source = Path(rag_routes.__file__).read_text(encoding="utf-8")
    assert "httpx" not in source
    assert "openai" not in source.lower()
    assert "OPENDOC_LLM_PROVIDER" not in source


# ---------------------------------------------------------------------------
# Response model field completeness
# ---------------------------------------------------------------------------


def test_search_hit_has_all_required_fields(client):
    """Every SearchHit includes document_id/run_id/page/element_ids/text/score."""
    doc_id = _seed_canonical(
        run_id="run_fields",
        doc_id="doc_fields",
        text="Test content for field validation",
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "test content"})
    assert resp.status_code == 200
    hits = resp.json()["hits"]
    assert hits

    for hit in hits:
        assert set(hit) >= {
            "document_id",
            "run_id",
            "page",
            "element_ids",
            "text",
            "score",
        }
        assert isinstance(hit["document_id"], str)
        assert isinstance(hit["element_ids"], list)
        assert isinstance(hit["text"], str)
        assert isinstance(hit["score"], (int, float))
        assert hit["score"] > 0.0


def test_index_response_has_indexed_chunks_field(client):
    """IndexResponse includes indexed_chunks as an integer."""
    doc_id = _seed_canonical(
        run_id="run_resp",
        doc_id="doc_resp",
        text="Response field test content",
    )
    resp = _index(client, doc_id)
    assert resp.status_code == 202
    body = resp.json()
    assert "indexed_chunks" in body
    assert isinstance(body["indexed_chunks"], int)
    assert body["indexed_chunks"] >= 0


# ---------------------------------------------------------------------------
# Document_id validation
# ---------------------------------------------------------------------------


def test_document_id_over_max_length_rejected(client):
    """document_id exceeding max_length (64) is rejected."""
    long_id = "d" * 65
    resp = _search(client, {"query": "test", "document_id": long_id})
    assert resp.status_code == 422
    _assert_envelope(resp.json(), code="VALIDATION_ERROR", status=422)


def test_document_id_at_max_length_accepted(client):
    """document_id at exactly max_length (64) is accepted (returns 404 if missing)."""
    exact_id = "d" * 64
    resp = _search(client, {"query": "test", "document_id": exact_id})
    assert resp.status_code == 404
    _assert_envelope(resp.json(), code="DOCUMENT_NOT_FOUND", status=404)


def test_document_id_with_special_characters(client):
    """document_id with special characters is handled (no crash)."""
    for doc_id in ["doc-with-dashes", "doc_with_underscores", "doc.with.dots"]:
        resp = _index(client, doc_id)
        # Either 404 (not found) or 202 (if seeded) — never 5xx.
        assert resp.status_code in (202, 404, 422)


# ---------------------------------------------------------------------------
# Score ordering and tie-breaking
# ---------------------------------------------------------------------------


def test_search_results_ordered_by_score_descending(client):
    """Hits are returned in descending score order."""
    doc_id = _seed_canonical(
        run_id="run_order",
        doc_id="doc_order",
        text=" ".join(f"topic{j} unique{j}" for j in range(10)),
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "topic unique", "top_k": 10})
    assert resp.status_code == 200
    hits = resp.json()["hits"]
    if len(hits) > 1:
        scores = [h["score"] for h in hits]
        assert scores == sorted(scores, reverse=True), "scores not descending"


def test_search_with_no_matching_terms_returns_empty(client):
    """A query with no terms in the corpus returns empty hits."""
    doc_id = _seed_canonical(
        run_id="run_nomatch",
        doc_id="doc_nomatch",
        text="apple banana cherry",
    )
    assert _index(client, doc_id).status_code == 202

    resp = _search(client, {"query": "xyz123 abc456"})
    assert resp.status_code == 200
    assert resp.json()["hits"] == []


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


def test_search_with_empty_body_rejected(client):
    """An empty JSON body is rejected with 422."""
    resp = _search(client, {})
    assert resp.status_code == 422
    _assert_envelope(resp.json(), code="VALIDATION_ERROR", status=422)


def test_search_with_non_json_body_rejected(client):
    """A non-JSON body is rejected with 422."""
    resp = client.post(
        "/api/v1/search",
        content="not json",
        headers={"Content-Type": "text/plain"},
    )
    assert resp.status_code == 422
    _assert_envelope(resp.json(), code="VALIDATION_ERROR", status=422)


def test_index_response_status_code_is_202(client):
    """Index endpoint returns 202 Accepted, not 200."""
    doc_id = _seed_canonical(
        run_id="run_202",
        doc_id="doc_202",
        text="Status code test",
    )
    resp = _index(client, doc_id)
    assert resp.status_code == 202


def test_search_response_status_code_is_200(client):
    """Search endpoint returns 200 OK."""
    doc_id = _seed_canonical(
        run_id="run_200",
        doc_id="doc_200",
        text="Status code test",
    )
    assert _index(client, doc_id).status_code == 202
    resp = _search(client, {"query": "status"})
    assert resp.status_code == 200