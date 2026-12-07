"""RAG search / index API (Phase 3.6 part 2).

Standalone ``APIRouter`` — not mounted on the shared ``api.app`` singleton
(OpenAPI/route assertions elsewhere stay untouched). Wire it up with::

    from opendoc_ai.api.rag_routes import router as rag_router
    app.include_router(rag_router)

Endpoints:

- ``POST /api/v1/search`` — TF-IDF cosine retrieval over the caller's
  workspace chunks (``documents:read``).
- ``POST /api/v1/documents/{document_id}/index`` — read each completed
  run's canonical artifact, chunk it, and ``save_chunks`` into
  ``rag_chunks`` (``documents:write``); returns 202 with
  ``{"indexed_chunks": n}``.

Retrieval is pure-Python TF-IDF (``opendoc_ai.rag``): no network, no LLM,
no heavy ML dependencies. Workspace scoping is mandatory on both routes.
Errors surface as the production envelope
(``code``/``message``/``request_id``/``details``) via the ``api.app``
exception handlers when those are registered on the hosting app.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from opendoc_ai.api.authz import Principal, require_authorization
from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session
from opendoc_ai.db.models import RagChunk
from opendoc_ai.db.repository import (
    artifacts_for_run,
    ensure_workspace,
    get_document,
    list_runs,
)
from opendoc_ai.export.json_export import from_json
from opendoc_ai.rag import chunk_document, save_chunks, search

router = APIRouter()


# ---------------------------------------------------------------------------
# Authorization dependencies (same pattern as api.app)
# ---------------------------------------------------------------------------


def _require_documents_read(request: Request) -> Principal:
    """Search uses the same permission as list/get document reads."""
    return require_authorization(request, "documents:read")


def _require_documents_write(request: Request) -> Principal:
    """Indexing persists chunks — same permission as document writes."""
    return require_authorization(request, "documents:write")


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4096)
    top_k: Optional[int] = Field(default=None, ge=1, le=100_000)
    document_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("query")
    @classmethod
    def query_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must be a non-empty string")
        return value


class SearchHit(BaseModel):
    document_id: str
    run_id: Optional[str] = None
    page: Optional[int] = None
    element_ids: list[str]
    text: str
    score: float


class SearchResponse(BaseModel):
    hits: list[SearchHit]


class IndexResponse(BaseModel):
    indexed_chunks: int


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/api/v1/search", response_model=SearchResponse)
def search_documents(
    body: SearchRequest,
    principal: Principal = Depends(_require_documents_read),
) -> SearchResponse:
    """Rank this workspace's indexed chunks against ``body.query``.

    ``top_k`` is capped at ``settings.rag_top_k``. When ``document_id`` is
    given it must exist inside the caller's workspace (cross-workspace → 404)
    and only that document's chunks are returned.
    """
    workspace = principal.workspace
    settings = get_settings()
    effective_top_k = settings.rag_top_k
    if body.top_k is not None:
        effective_top_k = min(body.top_k, settings.rag_top_k)
    effective_top_k = max(1, effective_top_k)

    with get_session() as session:
        ws = ensure_workspace(session, workspace)

        if body.document_id is not None:
            doc = get_document(session, body.document_id, ws.id)
            if doc is None:
                raise HTTPException(status_code=404, detail="document_not_found")

        # Fetch every positively-scored candidate so a document_id filter
        # cannot under-fill top_k; the store already loads the workspace
        # corpus, so a large ceiling only affects the final slice.
        try:
            candidates = search(
                session,
                ws.id,
                body.query,
                top_k=max(settings.rag_top_k, settings.rag_max_chunks),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if body.document_id is not None:
            candidates = [h for h in candidates if h.document_id == body.document_id]
        hits = candidates[:effective_top_k]
        if not hits:
            return SearchResponse(hits=[])

        chunk_ids = [h.chunk_id for h in hits]
        rows = list(
            session.scalars(select(RagChunk).where(RagChunk.id.in_(chunk_ids))).all()
        )
        run_by_chunk = {row.id: row.run_id for row in rows}

        return SearchResponse(
            hits=[
                SearchHit(
                    document_id=hit.document_id,
                    run_id=run_by_chunk.get(hit.chunk_id),
                    page=hit.page,
                    element_ids=list(hit.element_ids),
                    text=hit.text,
                    score=float(hit.score),
                )
                for hit in hits
            ]
        )


@router.post(
    "/api/v1/documents/{document_id}/index",
    response_model=IndexResponse,
    status_code=202,
)
def index_document(
    document_id: str,
    principal: Principal = Depends(_require_documents_write),
) -> IndexResponse:
    """Chunk + vector-persist every completed run of ``document_id``.

    For each ``succeeded`` run: load the ``canonical_document`` artifact,
    ``chunk_document``, then ``save_chunks`` (which replaces this document's
    prior index). Runs are applied oldest → newest so the latest extraction
    wins. Missing / unreadable artifacts are skipped. Returns 202 with the
    number of chunks in the final index (0 when nothing was indexable).
    """
    workspace = principal.workspace

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        doc = get_document(session, document_id, ws.id)
        if doc is None:
            raise HTTPException(status_code=404, detail="document_not_found")

        runs = list_runs(session, doc.id, ws.id)
        completed = [r for r in runs if r.status == "succeeded"]
        # list_runs is newest-first; apply oldest-first so the newest
        # completed run's chunks are the ones that remain after replaces.
        completed.reverse()

        if not completed:
            return IndexResponse(indexed_chunks=0)

        from opendoc_ai.storage.factory import get_store

        store = get_store()
        total = 0
        for run in completed:
            arts = artifacts_for_run(session, run.id)
            canonical_key = next(
                (a.object_key for a in arts if a.artifact_type == "canonical_document"),
                None,
            )
            if not canonical_key:
                continue
            try:
                raw = store.get(canonical_key)
                canonical = from_json(raw)
            except Exception:
                # Missing object or corrupt JSON: skip this run, never log
                # document content.
                continue
            chunks = chunk_document(canonical)
            if not chunks:
                continue
            ids = save_chunks(session, ws.id, doc.id, run.id, chunks)
            total = len(ids)

        return IndexResponse(indexed_chunks=total)
