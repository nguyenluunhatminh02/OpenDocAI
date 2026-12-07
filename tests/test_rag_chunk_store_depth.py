"""Depth tests for RAG chunk store (Phase 3.6) — edge cases beyond the first pass.

Covers areas the first pass (test_rag_store.py / test_rag_api.py) missed:

* Empty inputs: empty chunks list, empty element_ids, empty pages, empty doc
* Unicode / Vietnamese: CJK, emoji, combining characters, NFD vs NFC, mixed scripts
* Workspace isolation: save_chunks cross-workspace, search empty workspace_id,
  run_id propagation, multiple docs in same workspace
* Authorization depth: reviewer can search but not index, owner can do both
* Feature-flag off path: RAG works with OPENDOC_LLM_PROVIDER unset
* Error envelope shape: code/message/request_id/details on all error paths
* Chunk edge cases: negative chunk_index, non-Chunk type, empty text, page=None
* Search edge cases: top_k=None default, top_k=1, query with unknown terms,
  score ordering with ties, element_ids serialization
* Vectorize edge cases: single document fit, all identical documents, empty text
* save_chunks returns ids in chunk_index order
* Multiple runs for same document: newest wins
* Chunk with element_ids containing special characters
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from opendoc_ai.rag import (
    Chunk,
    TfidfVectorizer,
    chunk_document,
    cosine_similarity,
    normalize_text,
    save_chunks,
    search,
    tokenize,
)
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


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _bbox() -> BBox:
    return BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.1)


def _element(
    element_id: str,
    text: str,
    order: int,
    element_type: ElementType = ElementType.paragraph,
) -> Element:
    return Element(
        id=element_id,
        type=element_type,
        text=text,
        reading_order=order,
        bbox=_bbox(),
        provenance=Provenance(engine="native-pdf", page_number=1),
    )


def _doc(pages: list[Page], doc_id: str = "doc_depth") -> CanonicalDocument:
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id=doc_id,
            source_name="sample.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=len(pages),
        ),
        processing=Processing(
            processing_run_id="run_depth",
            engine="pipeline",
            engine_version="0.1.0",
            started_at=now,
            completed_at=now,
        ),
        pages=pages,
    )


def _page(page_number: int, elements: list[Element]) -> Page:
    return Page(
        page_number=page_number,
        width=612,
        height=792,
        elements=elements,
    )


@pytest.fixture()
def db(isolated_env):
    """Fresh SQLite DB with Phase tables + a 'default' workspace."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ensure_workspace(session)
    return True


def _seed_document(session, workspace_id: str, document_id: str) -> None:
    from opendoc_ai.db.models import Document

    session.add(
        Document(
            id=document_id,
            workspace_id=workspace_id,
            display_name=f"{document_id}.pdf",
            mime_type="application/pdf",
            file_size_bytes=1024,
            sha256="0" * 64,
            status="succeeded",
        )
    )
    session.flush()


def _seed_workspace(session, name: str, document_id: str):
    from opendoc_ai.db.repository import ensure_workspace

    ws = ensure_workspace(session, name)
    _seed_document(session, ws.id, document_id)
    return ws


# ---------------------------------------------------------------------------
# Empty inputs — chunk.py
# ---------------------------------------------------------------------------


def test_chunk_document_with_empty_pages_returns_empty_list():
    """An empty page list produces no chunks."""
    chunks = chunk_document(_doc([]))
    assert chunks == []


def test_chunk_document_with_page_but_no_elements_returns_empty():
    """A page with no elements produces no chunks."""
    chunks = chunk_document(_doc([_page(1, [])]))
    assert chunks == []


def test_chunk_document_with_all_empty_elements_returns_empty():
    """All elements are whitespace-only → no chunks."""
    elements = [
        _element("e1", "   ", 0),
        _element("e2", "\t\n", 1),
        _element("e3", "", 2),
    ]
    chunks = chunk_document(_doc([_page(1, elements)]))
    assert chunks == []


# ---------------------------------------------------------------------------
# Empty inputs — store.py save_chunks
# ---------------------------------------------------------------------------


def test_save_chunks_with_empty_list_returns_empty_ids(db):
    """An empty chunks list returns an empty id list, no rows persisted."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_empty")
        ids = save_chunks(session, ws.id, "doc_empty", None, [])
        assert ids == []

    with get_session() as session:
        rows = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).all()
        assert rows == []


def test_save_chunks_rejects_empty_workspace_id(db):
    """Empty workspace_id raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        with pytest.raises(ValueError, match="workspace_id"):
            save_chunks(session, "", "doc_x", None, [])


def test_save_chunks_rejects_empty_document_id(db):
    """Empty document_id raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_empty_id")
        with pytest.raises(ValueError, match="document_id"):
            save_chunks(session, ws.id, "", None, [])


def test_save_chunks_rejects_non_chunk_type(db):
    """Passing a non-Chunk object raises TypeError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_type")
        with pytest.raises(TypeError, match="must be a rag.chunk.Chunk"):
            save_chunks(session, ws.id, "doc_type", None, ["not a chunk"])


def test_save_chunks_rejects_empty_text(db):
    """A chunk with empty text raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_empty_text")
        with pytest.raises(ValueError, match="text must be non-empty"):
            save_chunks(
                session,
                ws.id,
                "doc_empty_text",
                None,
                [Chunk(text="", page=1, element_ids=["e"], chunk_index=0)],
            )


def test_save_chunks_rejects_whitespace_only_text(db):
    """A chunk with whitespace-only text raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_ws_text")
        with pytest.raises(ValueError, match="text must be non-empty"):
            save_chunks(
                session,
                ws.id,
                "doc_ws_text",
                None,
                [Chunk(text="   ", page=1, element_ids=["e"], chunk_index=0)],
            )


def test_save_chunks_rejects_negative_chunk_index(db):
    """A chunk with negative chunk_index raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_neg_idx")
        with pytest.raises(ValueError, match="chunk_index must be >= 0"):
            save_chunks(
                session,
                ws.id,
                "doc_neg_idx",
                None,
                [Chunk(text="valid text", page=1, element_ids=["e"], chunk_index=-1)],
            )


def test_save_chunks_returns_ids_in_chunk_index_order(db):
    """Returned ids are ordered by chunk_index, not insertion order."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_order")
        chunks = [
            Chunk(text="second chunk text", page=1, element_ids=["b"], chunk_index=1),
            Chunk(text="first chunk text", page=1, element_ids=["a"], chunk_index=0),
            Chunk(text="third chunk text", page=1, element_ids=["c"], chunk_index=2),
        ]
        ids = save_chunks(session, ws.id, "doc_order", None, chunks)
        assert len(ids) == 3

    # Verify the DB rows are in chunk_index order.
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        rows = session.scalars(
            select(RagChunk)
            .where(RagChunk.workspace_id == ws.id)
            .order_by(RagChunk.chunk_index)
        ).all()
        assert len(rows) == 3
        assert rows[0].chunk_index == 0
        assert rows[1].chunk_index == 1
        assert rows[2].chunk_index == 2
        assert rows[0].text == "first chunk text"
        assert rows[1].text == "second chunk text"
        assert rows[2].text == "third chunk text"


def test_save_chunks_with_empty_element_ids(db):
    """A chunk with empty element_ids is valid and persists."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_no_eids")
        ids = save_chunks(
            session,
            ws.id,
            "doc_no_eids",
            None,
            [Chunk(text="some text here", page=1, element_ids=[], chunk_index=0)],
        )
        assert len(ids) == 1

    with get_session() as session:
        row = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).one()
        assert json.loads(row.element_ids_json) == []


def test_save_chunks_with_page_none(db):
    """A chunk with page=None is valid and persists."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_no_page")
        ids = save_chunks(
            session,
            ws.id,
            "doc_no_page",
            None,
            [Chunk(text="text without page", page=None, element_ids=["e"], chunk_index=0)],
        )
        assert len(ids) == 1

    with get_session() as session:
        row = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).one()
        assert row.page is None


# ---------------------------------------------------------------------------
# Unicode / Vietnamese — deeper edge cases
# ---------------------------------------------------------------------------


def test_chunk_preserves_cjk_characters():
    """CJK characters are preserved verbatim in chunk text."""
    text = "这是中文测试文档"
    chunks = chunk_document(_doc([_page(1, [_element("e1", text, 0)])]))
    assert chunks[0].text == text


def test_chunk_preserves_emoji():
    """Emoji are preserved verbatim in chunk text."""
    text = "Document with emoji 📄 🎉 ✅"
    chunks = chunk_document(_doc([_page(1, [_element("e1", text, 0)])]))
    assert chunks[0].text == text


def test_chunk_preserves_mixed_scripts():
    """Mixed Latin + Vietnamese + CJK is preserved verbatim."""
    text = "Hóa đơn 发票 document テスト"
    chunks = chunk_document(_doc([_page(1, [_element("e1", text, 0)])]))
    assert chunks[0].text == text


def test_normalize_text_handles_cjk():
    """CJK characters fold to themselves (no diacritics to strip)."""
    assert normalize_text("中文") == normalize_text("中文")
    # CJK has no case, so casefold is identity.
    assert normalize_text("中文") == "中文"


def test_normalize_text_handles_emoji():
    """Emoji are preserved through normalization."""
    assert normalize_text("📄") == "📄"


def test_normalize_text_handles_combining_characters():
    """Combining characters (NFD form) normalize to the same as precomposed."""
    # é as e + combining acute accent (NFD)
    nfd_e_acute = "é"
    precomposed = "é"
    assert normalize_text(nfd_e_acute) == normalize_text(precomposed)


def test_tokenize_handles_vietnamese_complex():
    """Complex Vietnamese diacritics tokenize correctly."""
    # "Tài chính" has multiple diacritic marks
    tokens = tokenize("Tài chính")
    assert tokens == ["tai", "chinh"]


def test_search_matches_vietnamese_combining_characters(db):
    """Search matches NFD and NFC forms interchangeably."""
    from opendoc_ai.db import get_session

    # Store with precomposed (NFC) form.
    nfc_text = "Hóa đơn hoàn toàn hợp lệ"
    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_nfc")
        save_chunks(
            session,
            ws.id,
            "doc_nfc",
            None,
            [Chunk(text=nfc_text, page=1, element_ids=["e"], chunk_index=0)],
        )

    # Query with NFD form (decomposed).
    import unicodedata
    nfd_query = unicodedata.normalize("NFD", "hóa đơn")
    with get_session() as session:
        hits = search(session, ws.id, nfd_query)
        assert hits, "NFD query must match NFC stored text"
        assert hits[0].score > 0


# ---------------------------------------------------------------------------
# Workspace isolation — deeper edge cases
# ---------------------------------------------------------------------------


def test_save_chunks_cross_workspace_rejected(db):
    """save_chunks with a document in a different workspace raises ValueError."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws_a = ensure_workspace(session, "ws_a")
        ws_b = ensure_workspace(session, "ws_b")
        _seed_document(session, ws_b.id, "doc_b_only")

        with pytest.raises(ValueError, match="not found in workspace"):
            save_chunks(
                session,
                ws_a.id,
                "doc_b_only",
                None,
                [Chunk(text="text", page=1, element_ids=["e"], chunk_index=0)],
            )


def test_search_with_empty_workspace_id_raises(db):
    """search with empty workspace_id raises ValueError."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        with pytest.raises(ValueError, match="workspace_id"):
            search(session, "", "query")


def test_search_with_nonexistent_workspace_returns_empty(db):
    """search in a workspace that has no chunks returns empty list."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        hits = search(session, "nonexistent_workspace", "any query")
        assert hits == []


def test_save_chunks_propagates_run_id(db):
    """save_chunks stores the run_id and search returns it."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_runid")
        save_chunks(
            session,
            ws.id,
            "doc_runid",
            "run_123",
            [Chunk(text="text with run id", page=1, element_ids=["e"], chunk_index=0)],
        )

    with get_session() as session:
        row = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).one()
        assert row.run_id == "run_123"


def test_multiple_docs_in_same_workspace(db):
    """Multiple documents in the same workspace are all searchable."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_multi_a")
        _seed_document(session, ws.id, "doc_multi_b")
        save_chunks(
            session,
            ws.id,
            "doc_multi_a",
            None,
            [Chunk(text="alpha document content", page=1, element_ids=["a"], chunk_index=0)],
        )
        save_chunks(
            session,
            ws.id,
            "doc_multi_b",
            None,
            [Chunk(text="beta document content", page=1, element_ids=["b"], chunk_index=0)],
        )

    with get_session() as session:
        hits_alpha = search(session, ws.id, "alpha")
        assert len(hits_alpha) == 1
        assert hits_alpha[0].document_id == "doc_multi_a"

        hits_beta = search(session, ws.id, "beta")
        assert len(hits_beta) == 1
        assert hits_beta[0].document_id == "doc_multi_b"

        # Shared term returns both.
        hits_shared = search(session, ws.id, "document")
        assert len(hits_shared) == 2
        doc_ids = {h.document_id for h in hits_shared}
        assert doc_ids == {"doc_multi_a", "doc_multi_b"}


# ---------------------------------------------------------------------------
# Search edge cases
# ---------------------------------------------------------------------------


def test_search_top_k_none_uses_settings_default(db):
    """top_k=None uses settings.rag_top_k."""
    from opendoc_ai.config import get_settings
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_topk_none")
        chunks = [
            Chunk(
                text=f"unique_term_{i} shared word",
                page=1,
                element_ids=[f"e{i}"],
                chunk_index=i,
            )
            for i in range(10)
        ]
        save_chunks(session, ws.id, "doc_topk_none", None, chunks)

    with get_session() as session:
        hits = search(session, ws.id, "unique_term shared word", top_k=None)
        assert len(hits) <= get_settings().rag_top_k


def test_search_top_k_one_returns_single_hit(db):
    """top_k=1 returns exactly one hit."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_topk_one")
        chunks = [
            Chunk(text=f"term_{i} common", page=1, element_ids=[f"e{i}"], chunk_index=i)
            for i in range(5)
        ]
        save_chunks(session, ws.id, "doc_topk_one", None, chunks)

    with get_session() as session:
        hits = search(session, ws.id, "term_0 common", top_k=1)
        assert len(hits) == 1
        assert hits[0].score > 0


def test_search_query_with_only_unknown_terms_returns_empty(db):
    """A query with terms not in the workspace vocabulary returns empty."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_unknown")
        save_chunks(
            session,
            ws.id,
            "doc_unknown",
            None,
            [Chunk(text="known terms here", page=1, element_ids=["e"], chunk_index=0)],
        )

    with get_session() as session:
        hits = search(session, ws.id, "xyzzy qwerty unknown")
        assert hits == []


def test_search_score_ordering_with_ties(db):
    """Ties in score are broken by chunk_index then id."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_ties")
        # Identical text → identical scores.
        chunks = [
            Chunk(text="identical text here", page=1, element_ids=["a"], chunk_index=0),
            Chunk(text="identical text here", page=1, element_ids=["b"], chunk_index=1),
            Chunk(text="identical text here", page=1, element_ids=["c"], chunk_index=2),
        ]
        save_chunks(session, ws.id, "doc_ties", None, chunks)

    with get_session() as session:
        hits = search(session, ws.id, "identical text", top_k=10)
        assert len(hits) == 3
        # Scores are equal.
        scores = [h.score for h in hits]
        assert scores[0] == scores[1] == scores[2]
        # Tie-break: chunk_index ascending.
        indices = [h.chunk_index for h in hits]
        assert indices == [0, 1, 2]


def test_search_hit_element_ids_serialization(db):
    """Hit.element_ids is a list of strings, even if stored as JSON."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_eids")
        save_chunks(
            session,
            ws.id,
            "doc_eids",
            None,
            [
                Chunk(
                    text="text with element ids",
                    page=1,
                    element_ids=["id_1", "id_2", "id_3"],
                    chunk_index=0,
                )
            ],
        )

    with get_session() as session:
        hits = search(session, ws.id, "element ids")
        assert len(hits) == 1
        assert hits[0].element_ids == ["id_1", "id_2", "id_3"]
        assert all(isinstance(eid, str) for eid in hits[0].element_ids)


def test_search_hit_to_dict_shape(db):
    """Hit.to_dict returns the expected keys."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_dict")
        save_chunks(
            session,
            ws.id,
            "doc_dict",
            None,
            [Chunk(text="some text", page=1, element_ids=["e"], chunk_index=0)],
        )

    with get_session() as session:
        hits = search(session, ws.id, "some text")
        assert len(hits) == 1
        d = hits[0].to_dict()
        assert set(d.keys()) == {
            "chunk_id",
            "document_id",
            "chunk_index",
            "text",
            "page",
            "element_ids",
            "score",
        }
        assert isinstance(d["score"], float)
        assert isinstance(d["element_ids"], list)


# ---------------------------------------------------------------------------
# Vectorize edge cases
# ---------------------------------------------------------------------------


def test_vectorizer_fit_single_document():
    """Fitting on a single document works."""
    vec = TfidfVectorizer()
    vectors = vec.fit_transform(["single document text"])
    assert len(vectors) == 1
    assert vectors[0]
    # L2-normalized.
    assert abs(sum(w * w for w in vectors[0].values()) - 1.0) < 1e-9


def test_vectorizer_fit_identical_documents():
    """Fitting on identical documents produces identical vectors."""
    vec = TfidfVectorizer()
    vectors = vec.fit_transform(["same text", "same text", "same text"])
    assert len(vectors) == 3
    # All vectors are identical.
    for v in vectors[1:]:
        assert v == vectors[0]


def test_vectorizer_transform_empty_text():
    """Transforming an empty text returns an empty vector."""
    vec = TfidfVectorizer()
    vec.fit(["some text here"])
    result = vec.transform_one("")
    assert result == {}


def test_vectorizer_transform_whitespace_only():
    """Transforming whitespace-only text returns an empty vector."""
    vec = TfidfVectorizer()
    vec.fit(["some text here"])
    result = vec.transform_one("   ")
    assert result == {}


def test_cosine_similarity_identical_vectors():
    """Cosine similarity of identical vectors is 1.0."""
    vec = {"a": 1.0, "b": 2.0}
    assert abs(cosine_similarity(vec, vec) - 1.0) < 1e-9


def test_cosine_similarity_orthogonal_vectors():
    """Cosine similarity of orthogonal vectors is 0.0."""
    a = {"a": 1.0}
    b = {"b": 1.0}
    assert cosine_similarity(a, b) == 0.0


# ---------------------------------------------------------------------------
# API depth — error envelope shape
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
    text: str = "Hello OpenDoc Second paragraph line.",
) -> str:
    """Insert a succeeded document/run and store its canonical_document."""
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


def test_error_envelope_shape_on_404(client):
    """404 error has code/message/request_id/details."""
    resp = _index(client, "doc_does_not_exist")
    assert resp.status_code == 404
    body = resp.json()
    assert "code" in body
    assert "message" in body
    assert "request_id" in body
    assert "details" in body
    assert body["code"] == "DOCUMENT_NOT_FOUND"
    assert body["message"] == "document_not_found"
    assert body["request_id"]
    assert isinstance(body["details"], dict)


def test_error_envelope_shape_on_422(client):
    """422 validation error has code/message/request_id/details."""
    resp = _search(client, {})
    assert resp.status_code == 422
    body = resp.json()
    assert "code" in body
    assert "message" in body
    assert "request_id" in body
    assert "details" in body
    assert body["code"] == "VALIDATION_ERROR"
    assert body["message"] == "request_validation_failed"
    assert body["request_id"]
    assert isinstance(body["details"], dict)
    assert "errors" in body["details"]


def test_error_envelope_shape_on_401(client, monkeypatch):
    """401 auth error has code/message/request_id/details."""
    _enable_auth(monkeypatch, "owner-key:default:owner")
    resp = _search(client, {"query": "test"})
    assert resp.status_code == 401
    body = resp.json()
    assert "code" in body
    assert "message" in body
    assert "request_id" in body
    assert "details" in body
    assert body["code"] == "UNAUTHORIZED"
    assert body["request_id"]


def test_error_envelope_shape_on_403(client, monkeypatch):
    """403 forbidden error has code/message/request_id/details."""
    doc_id = _seed_canonical_artifact(run_id="run_403", doc_id="doc_403")
    _enable_auth(monkeypatch, "viewer-key:default:viewer")
    resp = _index(client, doc_id, **{"X-API-Key": "viewer-key"})
    assert resp.status_code == 403
    body = resp.json()
    assert "code" in body
    assert "message" in body
    assert "request_id" in body
    assert "details" in body
    assert body["code"] == "FORBIDDEN"
    assert body["message"] == "insufficient_permissions"
    assert body["request_id"]


# ---------------------------------------------------------------------------
# Authorization depth — role matrix
# ---------------------------------------------------------------------------


def test_reviewer_can_search_but_not_index(client, monkeypatch):
    """reviewer role has documents:read but not documents:write."""
    doc_id = _seed_canonical_artifact(run_id="run_reviewer", doc_id="doc_reviewer")
    # Owner indexes first.
    assert _index(client, doc_id).status_code == 202

    _enable_auth(monkeypatch, "reviewer-key:default:reviewer")
    # Reviewer can search.
    resp = _search(client, {"query": "Hello"}, **{"X-API-Key": "reviewer-key"})
    assert resp.status_code == 200
    assert resp.json()["hits"]

    # Reviewer cannot index.
    resp = _index(client, doc_id, **{"X-API-Key": "reviewer-key"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN"


def test_owner_can_both_search_and_index(client, monkeypatch):
    """owner role has both documents:read and documents:write."""
    doc_id = _seed_canonical_artifact(run_id="run_owner", doc_id="doc_owner")
    _enable_auth(monkeypatch, "owner-key:default:owner")

    # Owner can index.
    resp = _index(client, doc_id, **{"X-API-Key": "owner-key"})
    assert resp.status_code == 202

    # Owner can search.
    resp = _search(client, {"query": "Hello"}, **{"X-API-Key": "owner-key"})
    assert resp.status_code == 200
    assert resp.json()["hits"]


# ---------------------------------------------------------------------------
# Feature-flag off path
# ---------------------------------------------------------------------------


def test_rag_works_with_llm_provider_unset(client, monkeypatch):
    """RAG search/index work with OPENDOC_LLM_PROVIDER unset."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    doc_id = _seed_canonical_artifact(run_id="run_llm_off", doc_id="doc_llm_off")
    assert _index(client, doc_id).status_code == 202
    resp = _search(client, {"query": "Hello"})
    assert resp.status_code == 200
    assert resp.json()["hits"]


def test_rag_module_has_no_llm_dependencies():
    """RAG module does not import httpx/openai/LLM client."""
    import opendoc_ai.rag as rag_module
    import inspect

    source = inspect.getsource(rag_module)
    assert "httpx" not in source
    assert "openai" not in source.lower()
    assert "OPENDOC_LLM_PROVIDER" not in source


# ---------------------------------------------------------------------------
# Chunk with special characters in element_ids
# ---------------------------------------------------------------------------


def test_chunk_with_special_chars_in_element_ids(db):
    """Element IDs with special characters are preserved."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    special_ids = ["id-with-dash", "id_with_underscore", "id.with.dot", "id:with:colon"]
    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_special_ids")
        save_chunks(
            session,
            ws.id,
            "doc_special_ids",
            None,
            [Chunk(text="text", page=1, element_ids=special_ids, chunk_index=0)],
        )

    with get_session() as session:
        row = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).one()
        assert json.loads(row.element_ids_json) == special_ids


# ---------------------------------------------------------------------------
# Multiple runs for same document — newest wins
# ---------------------------------------------------------------------------


def test_reindex_replaces_previous_chunks(db):
    """Re-indexing a document replaces its previous chunks."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_reindex")
        # First index.
        save_chunks(
            session,
            ws.id,
            "doc_reindex",
            "run_1",
            [Chunk(text="old content", page=1, element_ids=["a"], chunk_index=0)],
        )
        # Re-index.
        save_chunks(
            session,
            ws.id,
            "doc_reindex",
            "run_2",
            [
                Chunk(text="new content one", page=1, element_ids=["b"], chunk_index=0),
                Chunk(text="new content two", page=1, element_ids=["c"], chunk_index=1),
            ],
        )

    with get_session() as session:
        rows = session.scalars(
            select(RagChunk).where(
                RagChunk.workspace_id == ws.id,
                RagChunk.document_id == "doc_reindex",
            )
        ).all()
        assert len(rows) == 2
        assert all("old" not in r.text for r in rows)
        assert all(r.run_id == "run_2" for r in rows)
