"""Hierarchy-free, page-aware chunking for the RAG store.

Groups *consecutive* elements (reading order) into chunks of roughly
``max_chars`` characters while never spanning a page boundary. The original
element text is kept verbatim — normalization for matching happens later in
``opendoc_ai.rag.vectorize``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from opendoc_ai.schemas import CanonicalDocument

DEFAULT_MAX_CHARS = 500

__all__ = ["DEFAULT_MAX_CHARS", "Chunk", "chunk_document"]


@dataclass
class Chunk:
    """A retrieval chunk with page / element provenance."""

    text: str
    page: int | None = None
    element_ids: list[str] = field(default_factory=list)
    chunk_index: int = 0

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "page": self.page,
            "element_ids": list(self.element_ids),
            "chunk_index": self.chunk_index,
        }


def _split_long(text: str, max_chars: int) -> list[str]:
    """Split an over-long element into ``max_chars`` pieces (no overlap)."""
    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


def chunk_document(
    doc: CanonicalDocument,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> list[Chunk]:
    """Chunk ``doc`` into ~``max_chars``-character pieces.

    Rules:

    - elements are taken in reading order within each page;
    - a chunk never mixes elements from two pages (page is tracked per chunk);
    - consecutive elements are packed until adding the next would exceed
      ``max_chars``;
    - a single element longer than ``max_chars`` is split into its own
      pieces (element integrity is only broken when unavoidable);
    - ``chunk_index`` is 0-based and increases across the whole document.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")

    chunks: list[Chunk] = []
    chunk_index = 0

    for page in doc.pages:
        elements = sorted(page.elements, key=lambda e: e.reading_order)

        parts: list[str] = []
        ids: list[str] = []
        length = 0

        def flush() -> None:
            nonlocal parts, ids, length, chunk_index
            if parts:
                chunks.append(
                    Chunk(
                        text=" ".join(parts).strip(),
                        page=page.page_number,
                        element_ids=list(dict.fromkeys(ids)),
                        chunk_index=chunk_index,
                    )
                )
                chunk_index += 1
            parts = []
            ids = []
            length = 0

        for element in elements:
            text = element.text.strip()
            if not text:
                continue

            if len(text) > max_chars:
                # Over-long element: close the current group, then emit pieces.
                flush()
                for piece in _split_long(text, max_chars):
                    chunks.append(
                        Chunk(
                            text=piece,
                            page=page.page_number,
                            element_ids=[element.id],
                            chunk_index=chunk_index,
                        )
                    )
                    chunk_index += 1
                continue

            added = len(text) + (1 if parts else 0)
            if parts and length + added > max_chars:
                flush()

            parts.append(text)
            ids.append(element.id)
            length += len(text) + (1 if len(parts) > 1 else 0)

        # Page boundary always closes the open chunk.
        flush()

    return chunks
