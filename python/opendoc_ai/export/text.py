"""Plain-text export from the canonical document.

Each page is separated by a stable marker line so downstream tooling can split
the output again. Text is emitted in reading order; table elements are expanded
into tab-separated rows from their structured cells.
"""

from __future__ import annotations

from opendoc_ai.schemas import CanonicalDocument, Element, ElementType

PAGE_SEPARATOR = "\n\n===== Page {page_number} =====\n"

# Separator placed between pages when joining (kept stable for tests/tooling).
PAGE_DIVIDER = "\n" + ("-" * 40) + "\n"


def _table_body(element: Element) -> str:
    """Render a table element as tab-separated rows."""
    if not element.cells:
        return element.text
    rows = element.row_count or (max(c.row for c in element.cells) + 1)
    cols = element.column_count or (max(c.column for c in element.cells) + 1)
    grid = {(c.row, c.column): c.text for c in element.cells}
    lines: list[str] = []
    for r in range(rows):
        lines.append("\t".join(grid.get((r, c), "") for c in range(cols)))
    return "\n".join(lines)


def _render_element(element: Element) -> str:
    if element.type is ElementType.table:
        return _table_body(element)
    return element.text


def canonical_to_text(doc: CanonicalDocument) -> str:
    """Render a canonical document as plain text with page separators.

    The output begins with a header line naming the source document, then one
    block per page introduced by a ``===== Page N =====`` marker.
    """
    parts: list[str] = [
        f"===== Document: {doc.document.source_name} =====",
        f"schema_version: {doc.schema_version}",
        "",
    ]

    for index, page in enumerate(doc.pages):
        if index:
            parts.append(PAGE_DIVIDER.rstrip("\n"))
        parts.append(PAGE_SEPARATOR.format(page_number=page.page_number).strip("\n"))
        blocks: list[str] = []
        for element in sorted(page.elements, key=lambda e: e.reading_order):
            rendered = _render_element(element)
            if rendered and rendered.strip():
                blocks.append(rendered)
        parts.append("\n\n".join(blocks))
        parts.append("")

    return "\n".join(parts).rstrip("\n") + "\n"
