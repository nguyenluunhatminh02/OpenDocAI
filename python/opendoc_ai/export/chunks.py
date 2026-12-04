"""Hierarchy-aware chunking for RAG (Retrieval-Augmented Generation).

Produces chunks that respect document structure (headings), reading order,
and page boundaries. Each chunk carries its heading context so retrievers
can rank by structural relevance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from opendoc_ai.schemas import CanonicalDocument, Element, ElementType


@dataclass
class Chunk:
    """A text chunk with structural metadata."""

    chunk_id: str
    text: str
    page_number: int
    element_ids: list[str]
    heading_path: list[str]
    source: str

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "chunk_id": self.chunk_id,
            "text": self.text,
            "page_number": self.page_number,
            "element_ids": self.element_ids,
            "heading_path": self.heading_path,
            "source": self.source,
        }


def _heading_level(element: Element) -> int:
    """Return heading level: title=1, section_heading=2, non-heading=0."""
    if element.type is ElementType.title:
        return 1
    if element.type is ElementType.section_heading:
        return 2
    return 0


def _push_heading(stack: list[tuple[int, str]], element: Element) -> None:
    """Push a heading onto ``stack``, trimming same-or-deeper levels.

    ``stack`` holds ``(level, text)`` tuples ordered shallow -> deep.
    """
    level = _heading_level(element)
    if level == 0:
        return
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, element.text.strip()))


def _path_of(stack: list[tuple[int, str]]) -> list[str]:
    return [text for _, text in stack if text]


def _split_long(text: str, max_chars: int, overlap: int) -> list[str]:
    """Split an over-long element into ``max_chars`` pieces with overlap."""
    step = max_chars - overlap
    if step <= 0:
        step = max_chars
    pieces: list[str] = []
    start = 0
    while start < len(text):
        pieces.append(text[start : start + max_chars])
        if start + max_chars >= len(text):
            break
        start += step
    return pieces


def chunk_document(
    doc: CanonicalDocument,
    max_chars: int = 1200,
    overlap: int = 100,
) -> list[dict[str, Any]]:
    """Chunk a canonical document for RAG retrieval.

    Args:
        doc: The canonical document to chunk.
        max_chars: Maximum characters per chunk (default 1200).
        overlap: Characters to overlap between consecutive chunks (default 100).

    Returns:
        List of chunk dictionaries with keys:
        - chunk_id: Unique identifier (format: ``chunk_{index:04d}``)
        - text: The chunk text
        - page_number: Page number where the chunk was produced (1-indexed)
        - element_ids: IDs of the elements contributing to this chunk
        - heading_path: Heading texts giving the chunk its structural context
        - source: Document source name

    The chunker respects:

    - reading order within each page;
    - page boundaries (a chunk never spans two pages);
    - element integrity (an element is only split when it alone exceeds
      ``max_chars``);
    - heading hierarchy (every chunk records the active heading path).
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if overlap < 0 or overlap >= max_chars:
        raise ValueError("overlap must satisfy 0 <= overlap < max_chars")

    source = doc.document.source_name
    chunks: list[Chunk] = []
    counter = 0

    def emit(text: str, page_number: int, ids: list[str], path: list[str]) -> None:
        nonlocal counter
        cleaned = text.strip()
        if not cleaned:
            return
        chunks.append(
            Chunk(
                chunk_id=f"chunk_{counter:04d}",
                text=cleaned,
                page_number=page_number,
                element_ids=list(dict.fromkeys(ids)),
                heading_path=list(path),
                source=source,
            )
        )
        counter += 1

    for page in doc.pages:
        elements = sorted(page.elements, key=lambda e: e.reading_order)
        stack: list[tuple[int, str]] = []

        parts: list[str] = []
        ids: list[str] = []
        length = 0
        path: list[str] = []

        def flush() -> None:
            nonlocal parts, ids, length, path
            if parts:
                emit(" ".join(parts), page.page_number, ids, path)
            parts = []
            ids = []
            length = 0
            path = []

        for element in elements:
            text = element.text.strip()
            if _heading_level(element):
                # A heading starts a new structural section: close the current
                # chunk so it does not inherit the deeper heading path.
                flush()
                _push_heading(stack, element)
            if not text:
                continue

            active = _path_of(stack)

            # Over-long element: flush current chunk then split cleanly.
            if len(text) > max_chars:
                flush()
                for piece in _split_long(text, max_chars, overlap):
                    emit(piece, page.page_number, [element.id], active)
                continue

            added = len(text) + (1 if parts else 0)
            if length + added > max_chars:
                tail = " ".join(parts)[-overlap:] if overlap and parts else ""
                flush()
                if tail and len(tail) + 1 + len(text) <= max_chars:
                    parts = [tail]
                    length = len(tail)
                    path = active

            if not parts:
                path = active
            parts.append(text)
            ids.append(element.id)
            length += len(text) + (1 if len(parts) > 1 else 0)

        flush()

    return [chunk.to_dict() for chunk in chunks]
