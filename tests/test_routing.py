from pathlib import Path

import pymupdf
import pytest

from opendoc_ai.routing import decide_route, detect_invisible_text_layer

FIXTURES = Path(__file__).parent / "fixtures"


def _page(name: str):
    doc = pymupdf.open(FIXTURES / name)
    return doc, doc.load_page(0)


def test_native_page_routes_native():
    doc, page = _page("simple.pdf")
    decision = decide_route(page)
    doc.close()
    assert decision.route.value == "native"


def test_blank_page_routes_ocr():
    doc, page = _page("blank.pdf")
    decision = decide_route(page)
    doc.close()
    assert decision.route.value == "ocr"
    assert decision.reason == "no_text_layer"


def test_invisible_text_is_detected():
    """A page whose text is rendered with alpha 0 (Tr 3) is suspect."""
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.insert_text((10, 50), "invisible ocr layer text", fontsize=10, render_mode=3)
    assert detect_invisible_text_layer(page) is True
    decision = decide_route(page)
    assert decision.route.value == "ocr"
    assert decision.reason == "invisible_ocr_text_layer"
    doc.close()


def test_normal_text_is_not_invisible():
    doc, page = _page("simple.pdf")
    assert detect_invisible_text_layer(page) is False
    doc.close()
