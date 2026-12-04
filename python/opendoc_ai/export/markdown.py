"""Markdown export from the canonical document.

Markdown is a convenience view; JSON remains the loss-preserving canonical
artifact (Master Plan §10.2 Stage H).
"""

from __future__ import annotations

from opendoc_ai.schemas import CanonicalDocument, ElementType


def _render_element(element) -> str:
    if element.type is ElementType.title:
        return f"# {element.text}"
    if element.type is ElementType.section_heading:
        return f"## {element.text}"
    if element.type is ElementType.list_item:
        return f"- {element.text}"
    if element.type is ElementType.caption:
        return f"_{element.text}_"
    return element.text


def to_markdown(doc: CanonicalDocument) -> str:
    parts: list[str] = []
    parts.append(f"<!-- document: {doc.document.source_name} -->")
    parts.append(f"<!-- schema_version: {doc.schema_version} -->")
    parts.append("")

    for page in doc.pages:
        parts.append(f"<!-- page {page.page_number} -->")
        if not page.elements:
            parts.append("")
            continue
        for element in sorted(page.elements, key=lambda e: e.reading_order):
            if not element.text:
                continue
            parts.append(_render_element(element))
            parts.append("")

    return "\n".join(parts).strip() + "\n"
