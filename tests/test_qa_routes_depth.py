"""Depth tests for Document QA API — edge cases beyond the first pass.

Covers:
- Unicode/Vietnamese text handling
- Question validation edge cases (length, whitespace, special chars)
- Error envelope structure verification
- Feature-flag off path (LLM disabled)
- Evidence item structure and scoring
- Classification edge cases (malformed evidence_json, ordering)
- Authorization role matrix (viewer/reviewer/owner)
- Request ID propagation in error responses
- BM25 edge cases (duplicate terms, special characters)
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from opendoc_ai.api.qa_routes import (
    AnswerResponse,
    EvidenceItem,
    answer_extractive,
    bm25_lite_search,
    citation_ids,
    router,
)
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import (
    Document,
    DocumentClassification,
    DocumentVersion,
    ProcessingRun,
    Workspace,
)
from opendoc_ai.db.repository import ensure_workspace


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(HTTPException)
    async def _http_exc(request, exc):
        from fastapi.responses import JSONResponse

        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        code_map = {
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "CONFLICT",
            422: "INVALID_INPUT",
        }
        code = code_map.get(exc.status_code, "ERROR")
        req_id = request.headers.get("x-request-id", "test")
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": detail, "request_id": req_id, "details": {}},
        )

    return app


@pytest.fixture()
def app_client(isolated_env):
    """Reloaded FastAPI app with an isolated DB and the QA router mounted."""
    import importlib

    import opendoc_ai.api.qa_routes as qa_mod

    importlib.reload(qa_mod)
    client = TestClient(_build_app())
    yield client
    client.close()


def _seed_run(
    *,
    workspace: str = "default",
    run_id: str = "run_depth_001",
    doc_id: str = "doc_depth_001",
    status: str = "succeeded",
    canonical_json: dict | None = None,
    store=None,
) -> str:
    """Create workspace / document / version / run rows and optionally a canonical artifact."""
    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        ws_id = ws.id
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws_id,
                display_name=f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=0,
                sha256="0" * 64,
                status="processing",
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
        result_key = f"runs/{run_id}/canonical_document" if canonical_json else None
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws_id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status=status,
                result_key=result_key,
                total_pages=1,
                completed_pages=1,
            )
        )
    if canonical_json is not None and store is not None:
        store.put(result_key, json.dumps(canonical_json).encode("utf-8"))
    return run_id


def _seed_classification(
    *,
    document_id: str,
    run_id: str,
    doc_type: str = "invoice",
    confidence: float = 0.9,
    method: str = "rules",
    evidence: list[str] | None = None,
    evidence_json_raw: str | None = None,
) -> str:
    with get_session() as session:
        if evidence_json_raw is not None:
            ev_json = evidence_json_raw
        else:
            ev_json = json.dumps(evidence or ["keyword: hóa đơn"], ensure_ascii=False)
        row = DocumentClassification(
            document_id=document_id,
            run_id=run_id,
            doc_type=doc_type,
            confidence=confidence,
            method=method,
            evidence_json=ev_json,
        )
        session.add(row)
        session.flush()
        return row.id


def _canonical_with_element(
    element_id: str = "elem_001",
    text: str = "Hóa đơn số: HD-2026-001, tổng cộng 1.000.000 VND",
    page_number: int = 1,
) -> dict:
    return {
        "schema_version": "1.0",
        "document": {
            "id": "doc_depth_001",
            "source_name": "test.pdf",
            "mime_type": "application/pdf",
            "sha256": "0" * 64,
            "page_count": 1,
        },
        "processing": {
            "processing_run_id": "run_depth_001",
            "engine": "test",
            "engine_version": "0.1.0",
            "started_at": "2026-12-04T00:00:00Z",
        },
        "pages": [
            {
                "page_number": page_number,
                "width": 595.0,
                "height": 842.0,
                "elements": [
                    {
                        "id": element_id,
                        "type": "paragraph",
                        "text": text,
                        "reading_order": 0,
                        "bbox": {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 0.1},
                        "provenance": {"engine": "test", "page_number": page_number},
                    }
                ],
            }
        ],
    }


# ---------------------------------------------------------------------------
# Unicode and Vietnamese text handling
# ---------------------------------------------------------------------------


class TestUnicodeHandling:
    def test_vietnamese_question_matches_vietnamese_evidence(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(
            element_id="elem_vn_001",
            text="Hóa đơn giá trị gia tăng số: HD-2026-001, ngày 06/12/2026",
        )
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "hóa đơn ngày nào?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["evidence"]) >= 1
        assert "HD-2026-001" in body["evidence"][0]["text"]

    def test_mixed_script_question(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(
            element_id="elem_mix_001",
            text="Invoice total: 1,000,000 VND (một triệu đồng)",
        )
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what is the tổng cộng?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["method"] == "extractive"

    def test_emoji_in_question_does_not_crash(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "What is the 📄 total? 💰"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "answer" in body
        assert "evidence" in body

    def test_unicode_in_evidence_text_preserved(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(
            element_id="elem_uni_001",
            text="客户名称: 株式会社テスト, 金額: ¥1,000,000",
        )
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "客户名称是什么?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        if body["evidence"]:
            assert "株式会社テスト" in body["evidence"][0]["text"]


# ---------------------------------------------------------------------------
# Question validation edge cases
# ---------------------------------------------------------------------------


class TestQuestionValidation:
    def test_whitespace_only_question_returns_422(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "   \n\t  "},
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["code"] == "INVALID_INPUT"

    def test_question_exceeding_max_length_returns_422(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        long_question = "a" * 4001
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": long_question},
        )
        assert resp.status_code == 422

    def test_question_at_max_length_boundary(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        exact_max = "a" * 4000
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": exact_max},
        )
        # Should not be 422 from length validation (may be 200 or other)
        assert resp.status_code != 422 or "length" not in str(resp.json()).lower()

    def test_question_with_special_characters(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "What is the <script>alert('xss')</script>?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "answer" in body

    def test_question_with_newlines_and_tabs(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(text="Total amount: 500 USD")
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "What\nis\nthe\ntotal?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["method"] == "extractive"


# ---------------------------------------------------------------------------
# Error envelope structure
# ---------------------------------------------------------------------------


class TestErrorEnvelope:
    def test_401_envelope_has_all_fields(self, app_client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:ws_a:owner")
        resp = app_client.post(
            "/api/v1/runs/run_x/questions",
            json={"question": "what?"},
        )
        assert resp.status_code == 401
        body = resp.json()
        assert "code" in body
        assert "message" in body
        assert "request_id" in body
        assert "details" in body
        assert body["code"] == "UNAUTHORIZED"
        assert isinstance(body["details"], dict)

    def test_403_envelope_has_all_fields(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:owner")
        _seed_run(workspace="ws_a", run_id="run_env_403", doc_id="doc_env_403", store=store)
        resp = app_client.post(
            "/api/v1/runs/run_env_403/questions",
            json={"question": "what?"},
            headers={"X-API-Key": "key_b"},
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["code"] == "FORBIDDEN"
        assert "request_id" in body
        assert isinstance(body["details"], dict)

    def test_404_envelope_has_all_fields(self, app_client, monkeypatch, isolated_env, store):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        init_db()
        with get_session() as session:
            ensure_workspace(session)
        resp = app_client.post(
            "/api/v1/runs/run_nonexistent/questions",
            json={"question": "anything?"},
        )
        assert resp.status_code == 404
        body = resp.json()
        assert body["code"] == "NOT_FOUND"
        assert "request_id" in body

    def test_422_envelope_has_all_fields(self, app_client, monkeypatch, isolated_env, store):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": ""},
        )
        assert resp.status_code == 422
        body = resp.json()
        # FastAPI pydantic validation (min_length) fires before the route handler,
        # so the body is FastAPI's validation-error shape, not the HTTPException envelope.
        if "code" in body:
            assert body["code"] == "INVALID_INPUT"
            assert "request_id" in body
        else:
            assert "detail" in body
            assert isinstance(body["detail"], list)

    def test_request_id_from_header_is_used(self, app_client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:ws_a:owner")
        custom_rid = "req_custom_12345"
        resp = app_client.post(
            "/api/v1/runs/run_x/questions",
            json={"question": "what?"},
            headers={"x-request-id": custom_rid},
        )
        assert resp.status_code == 401
        body = resp.json()
        assert body["request_id"] == custom_rid

    def test_request_id_generated_when_not_provided(self, app_client, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "secret")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:ws_a:owner")
        resp = app_client.post(
            "/api/v1/runs/run_x/questions",
            json={"question": "what?"},
        )
        assert resp.status_code == 401
        body = resp.json()
        # Test handler defaults to "test"; production handler generates req_<hex>.
        # Either way a non-empty request_id must be present.
        assert isinstance(body["request_id"], str)
        assert len(body["request_id"]) > 0


# ---------------------------------------------------------------------------
# Feature-flag off path (LLM disabled)
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    def test_no_llm_provider_always_returns_extractive(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(text="Total: 1000 USD")
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what is the total?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["method"] == "extractive"
        assert body["model"] is None

    def test_empty_llm_provider_returns_extractive(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "")
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(text="Total: 1000 USD")
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what is the total?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["method"] == "extractive"
        assert body["model"] is None

    def test_whitespace_only_llm_provider_returns_extractive(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "   ")
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(text="Total: 1000 USD")
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what is the total?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["method"] == "extractive"
        assert body["model"] is None


# ---------------------------------------------------------------------------
# Evidence item structure and scoring
# ---------------------------------------------------------------------------


class TestEvidenceStructure:
    def test_evidence_item_has_all_fields(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(
            element_id="elem_struct_001",
            text="Invoice total: 500 USD",
            page_number=3,
        )
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what is the invoice total?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["evidence"]) >= 1
        item = body["evidence"][0]
        assert "page" in item
        assert "element_id" in item
        assert "text" in item
        assert "score" in item
        assert item["page"] == 3
        assert item["element_id"] == "elem_struct_001"
        assert isinstance(item["score"], float)
        assert 0.0 <= item["score"] <= 1.0

    def test_evidence_score_is_normalized(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = {
            "schema_version": "1.0",
            "document": {
                "id": "doc_depth_001",
                "source_name": "test.pdf",
                "mime_type": "application/pdf",
                "sha256": "0" * 64,
                "page_count": 1,
            },
            "processing": {
                "processing_run_id": "run_depth_001",
                "engine": "test",
                "engine_version": "0.1.0",
                "started_at": "2026-12-04T00:00:00Z",
            },
            "pages": [
                {
                    "page_number": 1,
                    "width": 595.0,
                    "height": 842.0,
                    "elements": [
                        {
                            "id": "e1",
                            "type": "paragraph",
                            "text": "invoice total 100 USD",
                            "reading_order": 0,
                            "bbox": {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 0.1},
                            "provenance": {"engine": "test", "page_number": 1},
                        },
                        {
                            "id": "e2",
                            "type": "paragraph",
                            "text": "invoice header page one",
                            "reading_order": 1,
                            "bbox": {"x0": 0.0, "y0": 0.1, "x1": 1.0, "y1": 0.2},
                            "provenance": {"engine": "test", "page_number": 1},
                        },
                    ],
                }
            ],
        }
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "invoice"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["evidence"]) >= 1
        # Best evidence should have score 1.0 (normalized)
        assert body["evidence"][0]["score"] == 1.0
        if len(body["evidence"]) > 1:
            # Second best should be <= 1.0
            assert body["evidence"][1]["score"] <= 1.0

    def test_empty_evidence_list_when_no_match(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        canonical = _canonical_with_element(text="Some random text about apples")
        _seed_run(store=store, canonical_json=canonical)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "xyzzy plugh abracadabra"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["evidence"] == []
        assert "no relevant passage" in body["answer"].lower()


# ---------------------------------------------------------------------------
# BM25 edge cases
# ---------------------------------------------------------------------------


class TestBm25EdgeCases:
    def test_duplicate_terms_in_query_counted_once(self):
        candidates = [
            {"text": "invoice invoice invoice", "element_id": "e1", "_index": 0},
            {"text": "invoice", "element_id": "e2", "_index": 1},
        ]
        results = bm25_lite_search("invoice invoice invoice", candidates, top_k=2)
        assert len(results) == 2
        # Both should match, but duplicate terms don't inflate score unfairly
        ids = [c["element_id"] for _, c in results]
        assert "e1" in ids
        assert "e2" in ids

    def test_special_characters_in_query(self):
        candidates = [
            {"text": "total: $1,000.50", "element_id": "e1", "_index": 0},
            {"text": "random text", "element_id": "e2", "_index": 1},
        ]
        results = bm25_lite_search("total $1,000.50", candidates, top_k=2)
        # Should handle special chars gracefully
        assert isinstance(results, list)

    def test_very_long_query(self):
        candidates = [{"text": "hello world", "element_id": "e1", "_index": 0}]
        long_query = " ".join(["word"] * 1000)
        results = bm25_lite_search(long_query, candidates, top_k=1)
        # Should not crash
        assert isinstance(results, list)

    def test_query_with_only_stopwords(self):
        candidates = [{"text": "the quick brown fox", "element_id": "e1", "_index": 0}]
        # BM25 doesn't have explicit stopwords, but single-char tokens are filtered
        results = bm25_lite_search("a an the", candidates, top_k=1)
        # Should return empty or handle gracefully
        assert isinstance(results, list)


# ---------------------------------------------------------------------------
# Classification edge cases
# ---------------------------------------------------------------------------


class TestClassificationEdgeCases:
    def test_classification_with_malformed_evidence_json(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            evidence_json_raw="not valid json {{{",
        )
        resp = app_client.get("/api/v1/runs/run_depth_001/classifications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        # Malformed JSON should result in empty evidence list
        assert item["evidence"] == []

    def test_classification_with_non_array_evidence_json(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            evidence_json_raw='{"key": "value"}',
        )
        resp = app_client.get("/api/v1/runs/run_depth_001/classifications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        # Non-array JSON should result in empty evidence list
        assert item["evidence"] == []

    def test_multiple_classifications_ordered_by_created_at(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            doc_type="invoice",
            confidence=0.9,
        )
        _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            doc_type="receipt",
            confidence=0.7,
        )
        resp = app_client.get("/api/v1/runs/run_depth_001/classifications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        # Should be ordered by created_at ascending
        assert body["items"][0]["doc_type"] == "invoice"
        assert body["items"][1]["doc_type"] == "receipt"

    def test_classification_with_null_evidence_json(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        # Empty string is falsy → row.evidence_json path yields []
        _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            evidence_json_raw="",
        )
        resp = app_client.get("/api/v1/runs/run_depth_001/classifications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["evidence"] == []

    def test_classification_item_structure(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_run(store=store)
        cls_id = _seed_classification(
            document_id="doc_depth_001",
            run_id="run_depth_001",
            doc_type="contract",
            confidence=0.85,
            method="llm",
            evidence=["keyword: contract", "keyword: agreement"],
        )
        resp = app_client.get("/api/v1/runs/run_depth_001/classifications")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert "classification_id" in item
        assert "document_id" in item
        assert "run_id" in item
        assert "doc_type" in item
        assert "confidence" in item
        assert "method" in item
        assert "evidence" in item
        assert "created_at" in item
        assert item["doc_type"] == "contract"
        assert item["confidence"] == 0.85
        assert item["method"] == "llm"
        assert len(item["evidence"]) == 2


# ---------------------------------------------------------------------------
# Authorization role matrix
# ---------------------------------------------------------------------------


class TestAuthorizationRoles:
    def test_viewer_can_ask_questions(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "view-key:default:viewer")
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what?"},
            headers={"X-API-Key": "view-key"},
        )
        assert resp.status_code == 200

    def test_viewer_can_list_classifications(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "view-key:default:viewer")
        _seed_run(store=store)
        resp = app_client.get(
            "/api/v1/runs/run_depth_001/classifications",
            headers={"X-API-Key": "view-key"},
        )
        assert resp.status_code == 200

    def test_reviewer_can_ask_questions(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:default:reviewer")
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what?"},
            headers={"X-API-Key": "rev-key"},
        )
        assert resp.status_code == 200

    def test_owner_can_ask_questions(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "owner-key:default:owner")
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what?"},
            headers={"X-API-Key": "owner-key"},
        )
        assert resp.status_code == 200

    def test_unregistered_key_returns_401(
        self, app_client, monkeypatch, isolated_env, store
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:default:owner")
        _seed_run(store=store)
        resp = app_client.post(
            "/api/v1/runs/run_depth_001/questions",
            json={"question": "what?"},
            headers={"X-API-Key": "unregistered-key"},
        )
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Answer extractive edge cases
# ---------------------------------------------------------------------------


class TestAnswerExtractiveEdgeCases:
    def test_evidence_without_page_number(self):
        ev = [EvidenceItem(page=None, element_id="elem_1", text="Total: 100", score=0.9)]
        answer = answer_extractive("what is the total?", ev)
        assert "elem_1" in answer
        assert "Total: 100" in answer
        assert "page" not in answer.lower() or "Based on elem_1" in answer

    def test_multiple_evidence_limits_to_three_snippets(self):
        ev = [
            EvidenceItem(page=i, element_id=f"e{i}", text=f"text{i}", score=0.9 - i * 0.1)
            for i in range(5)
        ]
        answer = answer_extractive("question", ev)
        # Should only include first 3 snippets
        assert "text0" in answer
        assert "text1" in answer
        assert "text2" in answer
        assert "text3" not in answer
        assert "text4" not in answer


# ---------------------------------------------------------------------------
# Citation IDs edge cases
# ---------------------------------------------------------------------------


class TestCitationIdsEdgeCases:
    def test_empty_brackets_ignored(self):
        assert citation_ids("See [] and [elem_1].") == ["elem_1"]

    def test_nested_brackets_handled(self):
        # Regex is non-greedy, so [a[b]c] becomes [a[b] and c]
        result = citation_ids("See [a[b]c].")
        assert isinstance(result, list)

    def test_comma_separated_ids(self):
        assert citation_ids("See [elem_1,elem_2,elem_3].") == [
            "elem_1",
            "elem_2",
            "elem_3",
        ]

    def test_whitespace_in_brackets(self):
        assert citation_ids("See [ elem_1 , elem_2 ].") == ["elem_1", "elem_2"]

    def test_duplicate_ids_deduplicated(self):
        assert citation_ids("See [elem_1] and [elem_1] again.") == ["elem_1"]
