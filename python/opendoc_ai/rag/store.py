"""Workspace-scoped persistence and TF-IDF search for RAG chunks.

Storage model: ``rag_chunks`` rows with a sparse ``{term: weight}`` vector in
``vector_json`` (JSON-as-text, portable across SQLite/PostgreSQL). Search
re-fits TF-IDF over the *target workspace's* chunks only — workspace isolation
is mandatory and enforced by the ``workspace_id`` filter.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from opendoc_ai.config import get_settings
from opendoc_ai.db.models import Document, RagChunk
from opendoc_ai.rag.chunk import Chunk
from opendoc_ai.rag.vectorize import TfidfVectorizer, cosine_similarity

__all__ = ["Hit", "save_chunks", "search"]


@dataclass(frozen=True)
class Hit:
    """One scored search result."""

    chunk_id: str
    document_id: str
    chunk_index: int
    text: str
    page: int | None
    element_ids: list[str]
    score: float

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "chunk_index": self.chunk_index,
            "text": self.text,
            "page": self.page,
            "element_ids": list(self.element_ids),
            "score": self.score,
        }


def save_chunks(
    session: Session,
    workspace_id: str,
    document_id: str,
    run_id: str | None,
    chunks: Sequence[Chunk],
) -> list[str]:
    """Persist ``chunks`` for one document, replacing any prior index of it.

    Returns the created ``rag_chunks.id`` values in ``chunk_index`` order.

    The document must exist inside ``workspace_id`` (workspace isolation starts
    at write time). Vectors are fit over this save batch and stored as a sparse
    ``{term: weight}`` dict in ``vector_json``; ``search`` re-fits over the
    full workspace corpus so ranking stays correct as more documents land.
    """
    if not workspace_id:
        raise ValueError("workspace_id is required")
    if not document_id:
        raise ValueError("document_id is required")

    for i, chunk in enumerate(chunks):
        if not isinstance(chunk, Chunk):
            raise TypeError(
                f"chunks[{i}] must be a rag.chunk.Chunk, got {type(chunk).__name__}"
            )
        if not chunk.text or not chunk.text.strip():
            raise ValueError(f"chunks[{i}].text must be non-empty")
        if chunk.chunk_index < 0:
            raise ValueError(f"chunks[{i}].chunk_index must be >= 0")

    doc = session.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
        )
    )
    if doc is None:
        raise ValueError(
            f"document {document_id!r} not found in workspace {workspace_id!r}"
        )

    # Re-indexing replaces the previous chunk set for this document.
    session.execute(
        delete(RagChunk).where(
            RagChunk.workspace_id == workspace_id,
            RagChunk.document_id == document_id,
        )
    )

    ordered = sorted(chunks, key=lambda c: c.chunk_index)
    rows: list[RagChunk] = []
    for chunk in ordered:
        row = RagChunk(
            workspace_id=workspace_id,
            document_id=document_id,
            run_id=run_id,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            page=chunk.page,
            element_ids_json=json.dumps(list(chunk.element_ids), ensure_ascii=False),
            vector_json=None,
        )
        session.add(row)
        rows.append(row)
    session.flush()

    if rows:
        vectorizer = TfidfVectorizer()
        vectors = vectorizer.fit_transform([row.text for row in rows])
        for row, vector in zip(rows, vectors):
            row.vector_json = json.dumps(vector, ensure_ascii=False)
        session.flush()

    return [row.id for row in rows]


def search(
    session: Session,
    workspace_id: str,
    query: str,
    top_k: int | None = None,
) -> list[Hit]:
    """Rank this workspace's chunks against ``query`` with TF-IDF cosine.

    - Empty / whitespace-only ``query`` raises ``ValueError``.
    - ``top_k`` defaults to ``settings.rag_top_k``; results are capped at
      ``top_k`` and only strictly positive scores are returned.
    - Chunks from other workspaces are never considered.
    - Chunks belonging to soft-deleted documents (``documents.deleted_at``
      set) are excluded from both ranking and the fitted vocabulary.
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if not workspace_id:
        raise ValueError("workspace_id is required")

    if top_k is None:
        top_k = get_settings().rag_top_k
    if top_k < 1:
        raise ValueError("top_k must be >= 1")

    # Inner-join documents so soft-deleted parents drop out of the corpus:
    # their chunks must never surface in search results.
    rows = list(
        session.scalars(
            select(RagChunk)
            .join(Document, Document.id == RagChunk.document_id)
            .where(
                RagChunk.workspace_id == workspace_id,
                Document.deleted_at.is_(None),
            )
            .order_by(RagChunk.chunk_index, RagChunk.id)
        ).all()
    )
    if not rows:
        return []

    texts = [row.text for row in rows]
    vectorizer = TfidfVectorizer().fit(texts)
    query_vec = vectorizer.transform_one(query)
    if not query_vec:
        # Query has no terms seen in this workspace's vocabulary.
        return []

    scored: list[tuple[float, RagChunk]] = []
    for row, text in zip(rows, texts):
        score = cosine_similarity(query_vec, vectorizer.transform_one(text))
        if score > 0.0:
            scored.append((score, row))

    # Descending score; deterministic tie-break on chunk_index then id.
    scored.sort(key=lambda item: (-item[0], item[1].chunk_index, item[1].id))

    hits: list[Hit] = []
    for score, row in scored[:top_k]:
        try:
            element_ids = json.loads(row.element_ids_json or "[]")
        except (TypeError, ValueError):
            element_ids = []
        if not isinstance(element_ids, list):
            element_ids = []
        hits.append(
            Hit(
                chunk_id=row.id,
                document_id=row.document_id,
                chunk_index=row.chunk_index,
                text=row.text,
                page=row.page,
                element_ids=[str(e) for e in element_ids],
                score=float(score),
            )
        )
    return hits
