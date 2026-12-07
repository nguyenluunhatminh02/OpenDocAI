"""RAG core: page-aware chunking, pure-Python TF-IDF, workspace-scoped store.

Phase 3.6 part 1 — no network / LLM / heavy dependencies. Retrieval is
TF-IDF cosine over ``rag_chunks`` filtered by ``workspace_id``.
"""

from opendoc_ai.rag.chunk import DEFAULT_MAX_CHARS, Chunk, chunk_document
from opendoc_ai.rag.store import Hit, save_chunks, search
from opendoc_ai.rag.vectorize import (
    TfidfVectorizer,
    cosine_similarity,
    normalize_text,
    tokenize,
)

__all__ = [
    "DEFAULT_MAX_CHARS",
    "Chunk",
    "Hit",
    "TfidfVectorizer",
    "chunk_document",
    "cosine_similarity",
    "normalize_text",
    "save_chunks",
    "search",
    "tokenize",
]
