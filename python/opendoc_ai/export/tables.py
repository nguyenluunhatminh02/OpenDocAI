"""Table export: HTML + CSV from canonical table elements."""

from __future__ import annotations

import csv
import io
from html import escape

from opendoc_ai.schemas import Element, ElementType


def table_to_html(element: Element) -> str:
    if element.type is not ElementType.table or not element.cells:
        return ""
    grid: dict[tuple[int, int], str] = {}
    for cell in element.cells:
        grid[(cell.row, cell.column)] = cell.text
    rows = element.row_count or 0
    cols = element.column_count or 0
    out = io.StringIO()
    out.write("<table>\n")
    for r in range(rows):
        out.write("  <tr>")
        for c in range(cols):
            out.write(f"<td>{escape(grid.get((r, c), ''))}</td>")
        out.write("</tr>\n")
    out.write("</table>\n")
    return out.getvalue()


def table_to_csv(element: Element) -> str:
    if element.type is not ElementType.table or not element.cells:
        return ""
    rows = element.row_count or 0
    cols = element.column_count or 0
    grid: dict[tuple[int, int], str] = {(c.row, c.column): c.text for c in element.cells}
    out = io.StringIO()
    writer = csv.writer(out)
    for r in range(rows):
        writer.writerow([grid.get((r, c), "") for c in range(cols)])
    return out.getvalue()
