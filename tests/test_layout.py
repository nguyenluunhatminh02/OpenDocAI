"""Tests for the heuristic layout detector.

Fixtures are built in-memory with PyMuPDF so the test is self-contained and
deterministic.  No external engine or model is required.
"""

from __future__ import annotations

import pymupdf
import pytest

from opendoc_ai.layout.detector import ENGINE_NAME, classify_blocks, to_elements
from opendoc_ai.schemas import Element, ElementType


BODY_SIZE = 11.0


def _make_page() -> pymupdf.Page:
    """A single 300x500 page with a full vertical layout of regions."""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=500)

    # Title: clearly larger than body, near the top.
    page.insert_text((30, 55), "Quarterly Report", fontsize=22, fontname="hebo")
    # Section heading: larger than body, bold.
    page.insert_text((30, 105), "1. Introduction", fontsize=15, fontname="hebo")
    # Body paragraphs.
    page.insert_text((30, 140), "This is the first body paragraph.", fontsize=BODY_SIZE)
    page.insert_text((30, 160), "It has a second line of regular text.", fontsize=BODY_SIZE)
    # List item.
    page.insert_text((30, 195), "- first bullet item", fontsize=BODY_SIZE)
    # Caption under a figure.
    page.insert_text((30, 240), "Figure 1: Architecture overview", fontsize=9)
    # Footer near the bottom of the page.
    page.insert_text((30, 485), "Confidential - internal use only", fontsize=8)
    # Page number, very bottom centre.
    page.insert_text((145, 498), "1", fontsize=8)
    return page


@pytest.fixture()
def page() -> pymupdf.Page:
    return _make_page()


def test_title_and_heading_are_detected(page):
    blocks = classify_blocks(page)
    by_text = {b["text"]: b["type"] for b in blocks}

    assert by_text["Quarterly Report"] == "title"
    assert by_text["1. Introduction"] == "section_heading"
    # The title is the largest font and flagged bold.
    title_block = next(b for b in blocks if b["text"] == "Quarterly Report")
    assert title_block["font_size"] >= 20
    assert title_block["bold"] is True


def test_low_position_line_is_footer(page):
    blocks = classify_blocks(page)
    footer = next(b for b in blocks if "Confidential" in b["text"])
    assert footer["type"] == "footer"
    # It sits in the bottom band of the page.
    assert footer["bbox"].y0 >= page.rect.height * 0.85


def test_page_number_is_not_footer(page):
    blocks = classify_blocks(page)
    number = next(b for b in blocks if b["text"].strip() == "1")
    assert number["type"] in ("page_number", "footer")
    # On this page the numeric margin line is classified as a page number.
    assert number["type"] == "page_number"


def test_list_item_and_caption(page):
    blocks = classify_blocks(page)
    types = {b["text"]: b["type"] for b in blocks}
    assert types["- first bullet item"] == "list_item"
    assert types["Figure 1: Architecture overview"] == "caption"


def test_bbox_is_normalized_and_ordered(page):
    elements = to_elements(page, page_number=3)
    assert elements, "expected at least one element"
    for el in elements:
        assert isinstance(el, Element)
        assert el.bbox.coordinate_space.value == "normalized_0_1"
        assert 0.0 <= el.bbox.x0 <= el.bbox.x1 <= 1.0
        assert 0.0 <= el.bbox.y0 <= el.bbox.y1 <= 1.0
    # Reading order is contiguous from zero.
    assert [el.reading_order for el in elements] == list(range(len(elements)))


def test_provenance_and_ids(page):
    elements = to_elements(page, page_number=7)
    assert elements
    for el in elements:
        assert el.provenance.engine == ENGINE_NAME
        assert el.provenance.page_number == 7
        assert el.id.startswith("p7_l")
        assert isinstance(el.type, ElementType)


def test_image_block_becomes_figure():
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    # A tiny valid PNG inserted as an image block.
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    pix.clear_with(255)
    page.insert_image(pymupdf.Rect(20, 20, 80, 80), pixmap=pix)

    blocks = classify_blocks(page)
    figures = [b for b in blocks if b["type"] == "figure"]
    assert len(figures) == 1
    assert figures[0]["text"] == ""
    assert figures[0]["bbox"].width > 0


def test_empty_page_returns_empty_list():
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    assert classify_blocks(page) == []
    assert to_elements(page, page_number=1) == []


def test_rotation_is_applied_to_bbox():
    """A /Rotate 90 page must report bboxes in the rotated frame."""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((30, 50), "Rotated heading", fontsize=20)
    page.set_rotation(90)

    blocks = classify_blocks(page)
    assert blocks
    bbox = blocks[0]["bbox"]
    # classify_blocks returns points in the rotated frame (400x300); text near
    # the top-left of the unrotated page lands near the top-right after rotation.
    assert bbox.x0 / page.rect.width > 0.5
    assert bbox.y0 / page.rect.height < 0.2
