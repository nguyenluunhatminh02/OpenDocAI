"""HTML export from the canonical document.

Produces a self-contained, escaped HTML page with one ``<div class="page">``
section per source page. Tables prefer the structured ``Element.cells`` grid
(honouring row/column spans) and fall back to
:func:`opendoc_ai.export.tables.table_to_html` when only a flat element is
available. JSON remains the loss-preserving canonical artifact.
"""

from __future__ import annotations

from html import escape

from opendoc_ai.schemas import CanonicalDocument, Element, ElementType


def _inline(text: str) -> str:
    """Escape a text run and preserve hard line breaks."""
    return escape(text).replace("\n", "<br>\n")


def _table_to_html(element: Element) -> str:
    """Render a table element, using structured cells when present."""
    if not element.cells:
        # Deferred import keeps this module importable even if tables.py is
        # being edited independently.
        from opendoc_ai.export.tables import table_to_html

        return table_to_html(element)

    cells = element.cells
    rows = element.row_count or (max(c.row for c in cells) + 1)
    cols = element.column_count or (max(c.column for c in cells) + 1)
    header_rows = set(element.header_rows or [])

    grid = {(c.row, c.column): c for c in cells}
    covered: set[tuple[int, int]] = set()
    for cell in cells:
        for dr in range(cell.row_span):
            for dc in range(cell.column_span):
                if dr or dc:
                    covered.add((cell.row + dr, cell.column + dc))

    out: list[str] = ["<table>"]
    for r in range(rows):
        out.append("  <tr>")
        for c in range(cols):
            if (r, c) in covered:
                continue
            cell = grid.get((r, c))
            tag = "th" if r in header_rows else "td"
            attrs = ""
            if cell is not None:
                if cell.row_span > 1:
                    attrs += f' rowspan="{cell.row_span}"'
                if cell.column_span > 1:
                    attrs += f' colspan="{cell.column_span}"'
            text = escape(cell.text) if cell is not None else ""
            out.append(f"    <{tag}{attrs}>{text}</{tag}>")
        out.append("  </tr>")
    out.append("</table>")
    return "\n".join(out)


def _render_element(element: Element) -> str:
    """Render a single element to an HTML block (may be empty)."""
    kind = element.type
    text = _inline(element.text)

    if kind is ElementType.title:
        return f'<h1 class="title">{text}</h1>'
    if kind is ElementType.section_heading:
        return f'<h2 class="section-heading">{text}</h2>'
    if kind is ElementType.paragraph:
        return f'<p class="paragraph">{text}</p>'
    if kind is ElementType.list_item:
        return f'<li class="list-item">{text}</li>'
    if kind is ElementType.table:
        return _table_to_html(element)
    if kind in (ElementType.list,):
        return f'<div class="list">{text}</div>' if element.text else ""
    if kind is ElementType.caption:
        return f'<p class="caption">{text}</p>'
    if kind in (ElementType.figure, ElementType.image):
        if not element.text:
            return ""
        return f'<figure class="figure"><p>{text}</p></figure>'
    if kind is ElementType.formula:
        return f'<p class="formula">{text}</p>'
    if kind is ElementType.header:
        return f'<p class="header">{text}</p>'
    if kind is ElementType.footer:
        return f'<p class="footer">{text}</p>'
    if kind is ElementType.footnote:
        return f'<p class="footnote">{text}</p>'
    if kind is ElementType.page_number:
        return f'<p class="page-number">{text}</p>'
    if not element.text:
        return ""
    return f'<p class="unknown">{text}</p>'


def _render_elements(elements: list[Element]) -> list[str]:
    """Render elements in reading order, grouping consecutive list items."""
    parts: list[str] = []
    pending_list: list[str] = []

    def flush_list() -> None:
        if pending_list:
            parts.append('<ul class="list">')
            parts.extend(pending_list)
            parts.append("</ul>")
            pending_list.clear()

    for element in sorted(elements, key=lambda e: e.reading_order):
        if element.type is ElementType.list_item:
            rendered = _render_element(element)
            if rendered:
                pending_list.append(rendered)
            continue
        flush_list()
        rendered = _render_element(element)
        if rendered:
            parts.append(rendered)
    flush_list()
    return parts


def canonical_to_html(doc: CanonicalDocument) -> str:
    """Render a canonical document as a complete HTML5 page.

    All document text is HTML-escaped, so OCR/adapter output such as
    ``<script>`` is shown literally rather than executed.
    """
    source_name = escape(doc.document.source_name)

    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="vi">',
        "<head>",
        '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, initial-scale=1">',
        f"  <title>{source_name}</title>",
        "</head>",
        "<body>",
        f'<div class="document" data-schema-version="{escape(doc.schema_version)}">',
        f'  <h1 class="document-title">{source_name}</h1>',
    ]

    for page in doc.pages:
        parts.append(
            f'  <div class="page" data-page-number="{page.page_number}">'
        )
        parts.append(f'    <div class="page-label">Page {page.page_number}</div>')
        for block in _render_elements(page.elements):
            parts.extend(f"    {line}" for line in block.splitlines())
        parts.append("  </div>")

    parts.extend(["</div>", "</body>", "</html>"])

    return "\n".join(parts) + "\n"
