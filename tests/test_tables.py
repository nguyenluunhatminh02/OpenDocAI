"""Tests for table extraction module."""

from __future__ import annotations

import pytest

try:
    import pymupdf
    _HAS_PYMUPDF = True
except ImportError:
    pymupdf = None  # type: ignore
    _HAS_PYMUPDF = False


@pytest.fixture
def table_pdf_page():
    """Build a PDF page with a bordered 2x2 table using draw_rect + insert_text."""
    if not _HAS_PYMUPDF:
        pytest.skip("pymupdf not available")

    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)

    # Draw a bordered 2x2 table grid using draw_rect (one rect per cell).
    xs = [50, 150, 250]
    ys = [50, 120, 190]
    for ri in range(2):
        for ci in range(2):
            cell_rect = pymupdf.Rect(xs[ci], ys[ri], xs[ci + 1], ys[ri + 1])
            page.draw_rect(cell_rect, color=(0, 0, 0), width=1)

    # Insert text into cells
    page.insert_text((60, 90), "A", fontsize=14)
    page.insert_text((160, 90), "B", fontsize=14)
    page.insert_text((60, 160), "C", fontsize=14)
    page.insert_text((160, 160), "D", fontsize=14)

    return page


def test_extract_tables_finds_table(table_pdf_page):
    """Test that extract_tables finds at least one table with >=2 rows."""
    from opendoc_ai.tables.extractor import extract_tables

    if not hasattr(table_pdf_page, "find_tables"):
        pytest.skip("find_tables not available in this pymupdf version")

    elements = extract_tables(table_pdf_page, page_number=1)

    assert len(elements) >= 1, "Expected at least one table to be found"

    table_elem = elements[0]
    assert table_elem.type.value == "table"
    assert table_elem.row_count is not None
    assert table_elem.row_count >= 2, f"Expected >=2 rows, got {table_elem.row_count}"
    assert table_elem.column_count is not None
    assert table_elem.column_count >= 2, f"Expected >=2 columns, got {table_elem.column_count}"
    assert table_elem.cells is not None
    assert len(table_elem.cells) > 0
    assert table_elem.structure_status in ("full", "partial")
    assert table_elem.header_rows == [0]


def test_table_to_html_contains_table_tag(table_pdf_page):
    """Test that table_to_html produces HTML with <table> tag."""
    from opendoc_ai.tables.extractor import extract_tables, table_to_html

    if not hasattr(table_pdf_page, "find_tables"):
        pytest.skip("find_tables not available in this pymupdf version")

    elements = extract_tables(table_pdf_page, page_number=1)
    if not elements:
        pytest.skip("No tables found in fixture")

    html = table_to_html(elements[0])
    assert "<table>" in html
    assert "</table>" in html
    assert "<tr>" in html
    assert "<td>" in html


def test_table_to_csv_has_two_lines(table_pdf_page):
    """Test that table_to_csv produces CSV with 2 lines (one per row)."""
    from opendoc_ai.tables.extractor import extract_tables, table_to_csv

    if not hasattr(table_pdf_page, "find_tables"):
        pytest.skip("find_tables not available in this pymupdf version")

    elements = extract_tables(table_pdf_page, page_number=1)
    if not elements:
        pytest.skip("No tables found in fixture")

    csv_output = table_to_csv(elements[0])
    lines = [line for line in csv_output.strip().split("\n") if line.strip()]

    assert len(lines) >= 2, f"Expected >=2 CSV lines, got {len(lines)}"


def test_extract_tables_without_pymupdf():
    """Test that extract_tables returns empty list when pymupdf is unavailable."""
    import sys
    from unittest.mock import patch

    import importlib
    import opendoc_ai.tables.extractor as extractor_module

    # Temporarily hide pymupdf
    with patch.dict(sys.modules, {"pymupdf": None}):
        # Re-import to trigger the import guard
        importlib.reload(extractor_module)

        # Create a mock page object
        class MockPage:
            rect = type("obj", (object,), {"width": 100, "height": 100})()

        result = extractor_module.extract_tables(MockPage(), 1)
        assert result == []

    # CRITICAL: restore reload MUST run AFTER the patch exits, otherwise the
    # module is reloaded while pymupdf is still None and _HAS_PYMUPDF stays
    # False for every later test in the session (test pollution).
    importlib.reload(extractor_module)
