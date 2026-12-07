"""RAG core: chunking boundaries, TF-IDF store, workspace isolation.

Covers Phase 3.6 part 1 — ``opendoc_ai.rag`` (chunk / vectorize / store)
without network or heavy dependencies.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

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


def _doc(pages: list[Page], doc_id: str = "doc_rag") -> CanonicalDocument:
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
            processing_run_id="run_rag",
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
# chunk.py — boundaries, pages, indices
# ---------------------------------------------------------------------------


def test_chunk_groups_consecutive_elements_near_target_size():
    # 10 elements x 60 chars -> packed into ~500-char chunks.
    elements = [
        _element(f"e{i}", f"{i:02d} " + ("x" * 55), order=i) for i in range(10)
    ]
    chunks = chunk_document(_doc([_page(1, elements)]), max_chars=500)

    assert chunks, "expected at least one chunk"
    for chunk in chunks:
        assert len(chunk.text) <= 500
        assert chunk.page == 1
        assert chunk.element_ids
    # chunk_index is dense and 0-based across the document.
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    # Packing actually happened: some chunk must hold multiple elements.
    assert any(len(c.element_ids) > 1 for c in chunks)
    # Total element coverage without loss.
    covered = [eid for c in chunks for eid in c.element_ids]
    assert covered == [f"e{i}" for i in range(10)]


def test_chunk_never_spans_pages_and_tracks_page():
    page_one = _page(
        1,
        [
            _element("p1_a", "Trang một nội dung A", 0),
            _element("p1_b", "Trang một nội dung B", 1),
        ],
    )
    page_two = _page(
        2,
        [
            _element("p2_a", "Trang hai nội dung A", 0),
            _element("p2_b", "Trang hai nội dung B", 1),
        ],
    )
    # Tiny max_chars forces one element per chunk; still must not mix pages.
    chunks = chunk_document(_doc([page_one, page_two]), max_chars=10)

    assert chunks
    for chunk in chunks:
        prefixes = {eid.split("_")[0] for eid in chunk.element_ids}
        assert len(prefixes) == 1, f"chunk mixed pages: {chunk.element_ids}"
        assert chunk.page in (1, 2)
        if "p1_" in chunk.element_ids[0]:
            assert chunk.page == 1
        else:
            assert chunk.page == 2
    assert {c.page for c in chunks} == {1, 2}
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_chunk_splits_overlong_single_element():
    long_text = "y" * 1200
    chunks = chunk_document(
        _doc([_page(1, [_element("only", long_text, 0)])]),
        max_chars=500,
    )
    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk.text) <= 500
        assert chunk.element_ids == ["only"]
    assert sum(len(c.text) for c in chunks) == len(long_text)


def test_chunk_keeps_original_diacritics_for_display():
    text = "Hóa đơn hoàn toàn hợp lệ"
    chunks = chunk_document(_doc([_page(1, [_element("e1", text, 0)])]))
    assert chunks[0].text == text  # verbatim, not folded


def test_chunk_rejects_non_positive_max_chars():
    with pytest.raises(ValueError):
        chunk_document(_doc([_page(1, [])]), max_chars=0)


def test_chunk_skips_empty_elements():
    chunks = chunk_document(
        _doc(
            [
                _page(
                    1,
                    [
                        _element("empty", "   ", 0),
                        _element("real", "nội dung thật", 1),
                    ],
                )
            ]
        )
    )
    assert len(chunks) == 1
    assert chunks[0].element_ids == ["real"]


# ---------------------------------------------------------------------------
# vectorize.py — normalization + TF-IDF cosine
# ---------------------------------------------------------------------------


def test_normalize_text_is_diacritics_insensitive():
    assert normalize_text("hoàn toàn") == normalize_text("HOAN TOAN")
    assert normalize_text("Hoàn Toàn") == normalize_text("hoan toan")
    # đ folds to d as well.
    assert normalize_text("đầy đủ") == normalize_text("day du")


def test_tokenize_produces_folded_keys():
    assert tokenize("Hoàn toàn hợp lệ") == ["hoan", "toan", "hop", "le"]


def test_tfidf_fit_transform_and_cosine():
    docs = [
        "hóa đơn điện tử mẫu",
        "báo cáo tài chính quý",
        "hóa đơn và báo cáo",
    ]
    vec = TfidfVectorizer()
    vectors = vec.fit_transform(docs)
    assert len(vectors) == 3
    for v in vectors:
        assert v
        # L2-normalized.
        assert abs(sum(w * w for w in v.values()) - 1.0) < 1e-9

    query = vec.transform_one("hóa đơn")
    sims = [cosine_similarity(query, v) for v in vectors]
    assert sims[0] > 0
    assert sims[0] >= sims[1]  # exact topical match ranks first


def test_cosine_similarity_empty_vectors():
    assert cosine_similarity({}, {"a": 1.0}) == 0.0
    assert cosine_similarity({"a": 1.0}, {}) == 0.0
    assert cosine_similarity({}, {}) == 0.0


def test_vectorizer_requires_fit_before_transform():
    vec = TfidfVectorizer()
    with pytest.raises(RuntimeError):
        vec.transform_one("abc")


# ---------------------------------------------------------------------------
# store.py — persistence, search, isolation, top_k, empty query
# ---------------------------------------------------------------------------


def test_save_chunks_persists_rows_with_sparse_vector(db):
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_save")
        chunks = [
            Chunk(text="hóa đơn mẫu số 001", page=1, element_ids=["a", "b"], chunk_index=0),
            Chunk(text="trang hai có nội dung khác", page=2, element_ids=["c"], chunk_index=1),
        ]
        ids = save_chunks(session, ws.id, "doc_save", None, chunks)
        assert len(ids) == 2

    with get_session() as session:
        rows = session.scalars(
            select(RagChunk).where(RagChunk.workspace_id == ws.id)
        ).all()
        assert len(rows) == 2
        rows.sort(key=lambda r: r.chunk_index)
        assert rows[0].text == "hóa đơn mẫu số 001"
        assert rows[0].page == 1
        assert json.loads(rows[0].element_ids_json) == ["a", "b"]
        # Sparse {term: weight} dict in the DB column (preferred storage).
        vector = json.loads(rows[0].vector_json)
        assert isinstance(vector, dict) and vector
        assert all(isinstance(k, str) and isinstance(v, float) for k, v in vector.items())
        # Display text keeps diacritics.
        assert "hóa" in rows[0].text


def test_save_chunks_replaces_previous_index_for_document(db):
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import RagChunk
    from sqlalchemy import select

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_replace")
        save_chunks(
            session,
            ws.id,
            "doc_replace",
            None,
            [Chunk(text="phiên bản cũ", page=1, element_ids=["x"], chunk_index=0)],
        )
        save_chunks(
            session,
            ws.id,
            "doc_replace",
            None,
            [
                Chunk(text="phiên bản mới một", page=1, element_ids=["y"], chunk_index=0),
                Chunk(text="phiên bản mới hai", page=1, element_ids=["z"], chunk_index=1),
            ],
        )

    with get_session() as session:
        rows = session.scalars(
            select(RagChunk).where(
                RagChunk.workspace_id == ws.id,
                RagChunk.document_id == "doc_replace",
            )
        ).all()
        assert len(rows) == 2
        assert all("cũ" not in r.text for r in rows)


def test_save_chunks_rejects_foreign_document(db):
    from opendoc_ai.db import get_session
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws_a = ensure_workspace(session, "iso_a")
        ws_b = ensure_workspace(session, "iso_b")
        _seed_document(session, ws_b.id, "doc_only_b")
        with pytest.raises(ValueError, match="not found in workspace"):
            save_chunks(
                session,
                ws_a.id,
                "doc_only_b",
                None,
                [Chunk(text="x", page=1, element_ids=["e"], chunk_index=0)],
            )


def test_search_workspace_isolation(db):
    """A query in workspace A never returns workspace B's chunks."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws_a = _seed_workspace(session, "iso_a", "doc_a")
        ws_b = _seed_workspace(session, "iso_b", "doc_b")
        save_chunks(
            session,
            ws_a.id,
            "doc_a",
            None,
            [
                Chunk(
                    text="alphacorpus invoice tổng hợp báo cáo",
                    page=1,
                    element_ids=["a1"],
                    chunk_index=0,
                )
            ],
        )
        save_chunks(
            session,
            ws_b.id,
            "doc_b",
            None,
            [
                Chunk(
                    text="betacorpus invoice tổng hợp báo cáo",
                    page=1,
                    element_ids=["b1"],
                    chunk_index=0,
                )
            ],
        )

    with get_session() as session:
        # Distinctive term only in A.
        hits_a = search(session, ws_a.id, "alphacorpus", top_k=10)
        assert hits_a
        assert all("betacorpus" not in h.text for h in hits_a)
        assert all(h.document_id == "doc_a" for h in hits_a)

        # Distinctive term only in B.
        hits_b = search(session, ws_b.id, "betacorpus", top_k=10)
        assert hits_b
        assert all("alphacorpus" not in h.text for h in hits_b)

        # Shared term: each workspace only sees its own chunk.
        shared_a = search(session, ws_a.id, "invoice", top_k=10)
        shared_b = search(session, ws_b.id, "invoice", top_k=10)
        assert shared_a and shared_b
        assert all(h.document_id == "doc_a" for h in shared_a)
        assert all(h.document_id == "doc_b" for h in shared_b)

        # Query matching only B's vocabulary returns nothing in A.
        assert search(session, ws_a.id, "betacorpus", top_k=10) == []
        assert search(session, ws_b.id, "alphacorpus", top_k=10) == []


def test_search_respects_top_k(db):
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_topk")
        chunks = [
            Chunk(
                text=f"giraffe sighting number {i} at the savanna enclosure",
                page=1,
                element_ids=[f"g{i}"],
                chunk_index=i,
            )
            for i in range(8)
        ]
        save_chunks(session, ws.id, "doc_topk", None, chunks)

    with get_session() as session:
        hits = search(session, ws.id, "giraffe savanna", top_k=3)
        assert len(hits) == 3
        # Scores are non-increasing.
        scores = [h.score for h in hits]
        assert scores == sorted(scores, reverse=True)
        assert all(h.score > 0 for h in hits)
        # Asking for more than exist still works.
        assert len(search(session, ws.id, "giraffe savanna", top_k=100)) == 8
        # top_k must be positive.
        with pytest.raises(ValueError, match="top_k"):
            search(session, ws.id, "giraffe", top_k=0)


def test_search_diacritics_insensitive_match(db):
    """'hoàn toàn' stored, 'hoan toan' queried (and the reverse)."""
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_dia")
        save_chunks(
            session,
            ws.id,
            "doc_dia",
            None,
            [
                Chunk(
                    text="Hóa đơn hoàn toàn hợp lệ theo quy định",
                    page=1,
                    element_ids=["d1"],
                    chunk_index=0,
                ),
                Chunk(
                    text="lien quan den tien te khac biet",
                    page=1,
                    element_ids=["d2"],
                    chunk_index=1,
                ),
            ],
        )

    with get_session() as session:
        hits = search(session, ws.id, "hoan toan")
        assert hits, "accented document must match unaccented query"
        assert hits[0].chunk_index == 0
        assert hits[0].score > 0
        # Returned text keeps original diacritics for display.
        assert "hoàn toàn" in hits[0].text

        # Reverse: unaccented document, accented query.
        hits2 = search(session, ws.id, "HOÀN TOÀN")
        assert hits2 and hits2[0].chunk_index == 0


def test_search_empty_query_raises(db):
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_q")
        save_chunks(
            session,
            ws.id,
            "doc_q",
            None,
            [Chunk(text="nội dung", page=1, element_ids=["e"], chunk_index=0)],
        )
        with pytest.raises(ValueError, match="non-empty"):
            search(session, ws.id, "")
        with pytest.raises(ValueError, match="non-empty"):
            search(session, ws.id, "   ")
        with pytest.raises(ValueError, match="non-empty"):
            search(session, ws.id, None)  # type: ignore[arg-type]


def test_search_returns_empty_for_unknown_workspace(db):
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_only")
        save_chunks(
            session,
            ws.id,
            "doc_only",
            None,
            [Chunk(text="unique_ws_content", page=1, element_ids=["e"], chunk_index=0)],
        )
        # A workspace that has no chunks at all.
        assert search(session, "ws_does_not_exist", "unique_ws_content") == []
        # A query with no overlapping vocabulary.
        assert search(session, ws.id, "zzzqqqxyzzy") == []


def test_search_hit_shape_and_ordering(db):
    from opendoc_ai.db import get_session

    with get_session() as session:
        ws = _seed_workspace(session, "default", "doc_shape")
        save_chunks(
            session,
            ws.id,
            "doc_shape",
            None,
            [
                Chunk(text="kỳ thi cuối kỳ", page=1, element_ids=["s1"], chunk_index=0),
                Chunk(
                    text="kỳ thi giữa kỳ có bài tập",
                    page=1,
                    element_ids=["s2", "s3"],
                    chunk_index=1,
                ),
            ],
        )

    with get_session() as session:
        hits = search(session, ws.id, "kỳ thi", top_k=5)
        assert len(hits) == 2
        for hit in hits:
            assert isinstance(hit.text, str) and hit.text
            assert hit.page == 1
            assert isinstance(hit.element_ids, list) and hit.element_ids
            assert isinstance(hit.score, float)
            assert hit.document_id == "doc_shape"
            assert hit.chunk_index in (0, 1)
            d = hit.to_dict()
            assert set(d) == {
                "chunk_id",
                "document_id",
                "chunk_index",
                "text",
                "page",
                "element_ids",
                "score",
            }
