"""Table extraction via PyMuPDF's page.find_tables().

Exposes:
  - extract_tables(page, page_number) -> list[Element]
  - table_to_html(element) -> str
  - table_to_csv(element) -> str

All heavy deps are import-guarded so the module loads without pymupdf.
"""

from __future__ import annotations

import csv
import io
from html import escape

try:
    import pymupdf
    _HAS_PYMUPDF = True
except ImportError:
    pymupdf = None  # type: ignore
    _HAS_PYMUPDF = False

from opendoc_ai.schemas import (
    BBox,
    CoordinateSpace,
    Element,
    ElementType,
    Origin,
    Provenance,
    TableCell,
)


def _norm_bbox(x0: float, y0: float, x1: float, y1: float, w: float, h: float) -> BBox:
    """Normalize a bbox to [0,1] in page_points_top_left space."""
    def clamp(v: float) -> float:
        return min(1.0, max(0.0, v))
    return BBox(
        x0=clamp(x0 / w) if w else 0.0,
        y0=clamp(y0 / h) if h else 0.0,
        x1=clamp(x1 / w) if w else 0.0,
        y1=clamp(y1 / h) if h else 0.0,
        coordinate_space=CoordinateSpace.normalized_0_1,
        origin=Origin.top_left,
    )


def extract_tables(page, page_number: int) -> list[Element]:
    """Extract tables from a PyMuPDF page.

    Args:
        page: pymupdf.Page object
        page_number: 1-indexed page number

    Returns:
        list[Element] with type='table', row_count, column_count,
        cells=[TableCell(...)], header_rows=[0], structure_status='full'|'partial'
    """
    if not _HAS_PYMUPDF:
        return []

    if not hasattr(page, "find_tables"):
        return []

    try:
        table_finder = page.find_tables()
    except Exception:
        return []

    if not table_finder or not hasattr(table_finder, "tables"):
        return []

    elements: list[Element] = []
    w, h = page.rect.width, page.rect.height

    for idx, table in enumerate(table_finder.tables):
        row_count = getattr(table, "row_count", 0)
        col_count = getattr(table, "col_count", 0)
        bbox_raw = getattr(table, "bbox", (0, 0, 0, 0))
        extract_data = table.extract() if hasattr(table, "extract") else []

        cells: list[TableCell] = []
        for r_idx, row_data in enumerate(extract_data):
            for c_idx, cell_text in enumerate(row_data):
                text = cell_text if cell_text else ""
                cells.append(
                    TableCell(
                        row=r_idx,
                        column=c_idx,
                        row_span=1,
                        column_span=1,
                        text=text,
                        bbox=None,
                    )
                )

        header_rows = [0] if row_count > 0 else []
        structure_status = "full" if row_count > 0 and col_count > 0 else "partial"

        bbox = _norm_bbox(
            bbox_raw[0], bbox_raw[1], bbox_raw[2], bbox_raw[3], w, h
        )

        element = Element(
            id=f"p{page_number}_t{idx:03d}",
            type=ElementType.table,
            text="",
            reading_order=len(elements),
            bbox=bbox,
            confidence=None,
            provenance=Provenance(engine="pymupdf-tables", page_number=page_number),
            row_count=row_count,
            column_count=col_count,
            cells=cells,
            header_rows=header_rows,
            structure_status=structure_status,
            html_artifact=None,
        )
        elements.append(element)

    return elements


def table_to_html(element: Element) -> str:
    """Convert a table Element to HTML.

    Args:
        element: Element with type='table'

    Returns:
        HTML string with <table>, <tr>, <td> tags
    """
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
    """Convert a table Element to CSV.

    Args:
        element: Element with type='table'

    Returns:
        CSV string with one row per line
    """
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
