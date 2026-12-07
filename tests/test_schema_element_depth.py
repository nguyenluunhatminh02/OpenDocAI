"""TEST-DEPTH: Element schema edge cases not covered by first-pass tests.

Complements ``test_schema.py`` (basic bbox/confidence), ``test_schema_validate.py``
(extraction validation), ``test_canonical_schema.py`` (JSON schema contract,
Element.required drift) and ``test_pipeline_wiring.py`` (KIE flag) with:

- Empty input: empty text / children / attributes, empty page element list
- Vietnamese unicode: NFC/NFD element text, mixed scripts, combining marks
- Boundary values: reading_order, confidence 0.0/1.0/None, bbox corners
- Feature-flag off: ``OPENDOC_EXTRACT_SCHEMA`` unset keeps KIE offline
- Error envelope shape: ValidationError.errors() structure on Element/BBox/Confidence
- Table-specific fields, parent/children, ElementType enum, JSON roundtrips

No network: all tests are offline and use in-memory data.
"""

from __future__ import annotations

import unicodedata

import pytest
from pydantic import ValidationError

from opendoc_ai.schemas import (
    BBox,
    CanonicalDocument,
    Confidence,
    DocumentMeta,
    Element,
    ElementType,
    Page,
    Processing,
    Provenance,
    TableCell,
)
from opendoc_ai.schemas.document import CoordinateSpace, Origin


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _minimal_element(**overrides):
    """Build a minimal valid Element with sensible defaults."""
    kwargs = dict(
        id="e1",
        type=ElementType.paragraph,
        text="Sample text",
        reading_order=0,
        bbox=BBox(x0=0.0, y0=0.0, x1=0.5, y1=0.1),
        provenance=Provenance(engine="test", page_number=1),
    )
    kwargs.update(overrides)
    return Element(**kwargs)


def _minimal_document_with_element(element: Element) -> CanonicalDocument:
    """Build a minimal CanonicalDocument containing one element."""
    return CanonicalDocument(
        schema_version="1.0",
        document=DocumentMeta(
            id="doc_1",
            source_name="test.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=1,
        ),
        processing=Processing(
            processing_run_id="run_1",
            engine="test",
            engine_version="0.1.0",
            started_at="2026-12-07T00:00:00Z",
        ),
        pages=[
            Page(
                page_number=1,
                width=595.0,
                height=842.0,
                elements=[element],
            )
        ],
    )


# ---------------------------------------------------------------------------
# Empty input
# ---------------------------------------------------------------------------


def test_element_empty_text_is_valid():
    """Element with empty text string is valid (not None)."""
    el = _minimal_element(text="")
    assert el.text == ""
    assert isinstance(el.text, str)


def test_element_empty_children_list():
    """Element with empty children list is valid."""
    el = _minimal_element(children=[])
    assert el.children == []
    assert isinstance(el.children, list)


def test_element_empty_attributes_dict():
    """Element with empty attributes dict is valid."""
    el = _minimal_element(attributes={})
    assert el.attributes == {}
    assert isinstance(el.attributes, dict)


def test_element_with_populated_attributes():
    """Element accepts arbitrary attributes in the dict."""
    attrs = {"font_size": 12, "bold": True, "color": "#000000"}
    el = _minimal_element(attributes=attrs)
    assert el.attributes == attrs
    assert el.attributes["font_size"] == 12


# ---------------------------------------------------------------------------
# Vietnamese unicode
# ---------------------------------------------------------------------------


def test_element_vietnamese_text_nfc():
    """Element text with Vietnamese diacritics (NFC normalized)."""
    vn_text = "Hóa đơn số INV-001 của Công ty TNHH MTV"
    nfc = unicodedata.normalize("NFC", vn_text)
    el = _minimal_element(text=nfc)
    assert el.text == nfc
    assert "Hóa đơn" in el.text
    assert "Công ty" in el.text


def test_element_vietnamese_text_nfd():
    """Element text with Vietnamese diacritics (NFD normalized) is preserved."""
    vn_text = "Tổng công ty phát hành hóa đơn"
    nfd = unicodedata.normalize("NFD", vn_text)
    el = _minimal_element(text=nfd)
    # Pydantic preserves the string as-is
    assert el.text == nfd
    # Can normalize back to NFC
    assert unicodedata.normalize("NFC", el.text) == unicodedata.normalize("NFC", vn_text)


def test_element_mixed_script_text():
    """Element text with mixed Vietnamese, English, and numbers."""
    mixed = "Invoice INV-001: Tổng số tiền 1.000.000 VNĐ"
    el = _minimal_element(text=mixed)
    assert el.text == mixed
    assert "INV-001" in el.text
    assert "Tổng số tiền" in el.text
    assert "1.000.000" in el.text


def test_element_unicode_combining_characters():
    """Element text with combining characters is preserved (not NFC-folded)."""
    text_with_combining = "café"  # e + combining acute accent
    el = _minimal_element(text=text_with_combining)
    assert el.text == text_with_combining
    # Length includes the combining character (5 code points)
    assert len(el.text) == 5
    assert unicodedata.combining(el.text[-1]) != 0


def test_element_emoji_in_text():
    """Element text with emoji is valid."""
    text_with_emoji = "Section 1 ✅ Approved"
    el = _minimal_element(text=text_with_emoji)
    assert el.text == text_with_emoji
    assert "✅" in el.text


# ---------------------------------------------------------------------------
# Boundary values
# ---------------------------------------------------------------------------


def test_element_reading_order_zero():
    """Element with reading_order=0 is valid (first element)."""
    el = _minimal_element(reading_order=0)
    assert el.reading_order == 0


def test_element_reading_order_large():
    """Element with large reading_order is valid."""
    el = _minimal_element(reading_order=999999)
    assert el.reading_order == 999999


def test_element_reading_order_negative_accepted():
    """Element with negative reading_order: Pydantic int accepts it (documents current behavior)."""
    el = _minimal_element(reading_order=-1)
    assert el.reading_order == -1


def test_confidence_boundary_zero():
    """Confidence with value=0.0 is valid."""
    conf = Confidence(value=0.0)
    assert conf.value == 0.0


def test_confidence_boundary_one():
    """Confidence with value=1.0 is valid."""
    conf = Confidence(value=1.0)
    assert conf.value == 1.0


def test_confidence_none_is_valid():
    """Confidence with value=None is valid (optional)."""
    conf = Confidence(value=None)
    assert conf.value is None


def test_element_with_confidence_zero():
    """Element with confidence=0.0 is valid."""
    el = _minimal_element(confidence=Confidence(value=0.0))
    assert el.confidence.value == 0.0


def test_element_with_confidence_one():
    """Element with confidence=1.0 is valid."""
    el = _minimal_element(confidence=Confidence(value=1.0))
    assert el.confidence.value == 1.0


def test_element_without_confidence():
    """Element without confidence (None) is valid."""
    el = _minimal_element(confidence=None)
    assert el.confidence is None


# ---------------------------------------------------------------------------
# Table-specific fields
# ---------------------------------------------------------------------------


def test_element_table_with_row_and_column_count():
    """Table element with row_count and column_count."""
    el = _minimal_element(
        type=ElementType.table,
        row_count=3,
        column_count=4,
    )
    assert el.type == ElementType.table
    assert el.row_count == 3
    assert el.column_count == 4


def test_element_table_with_cells():
    """Table element with cells list."""
    cells = [
        TableCell(row=0, column=0, text="Header 1"),
        TableCell(row=0, column=1, text="Header 2"),
        TableCell(row=1, column=0, text="Data 1"),
    ]
    el = _minimal_element(
        type=ElementType.table,
        cells=cells,
    )
    assert len(el.cells) == 3
    assert el.cells[0].text == "Header 1"
    assert el.cells[1].row == 0
    assert el.cells[1].column == 1


def test_element_table_with_header_rows():
    """Table element with header_rows list."""
    el = _minimal_element(
        type=ElementType.table,
        header_rows=[0, 1],
    )
    assert el.header_rows == [0, 1]


def test_element_table_with_structure_status():
    """Table element with structure_status."""
    for status in ["full", "partial", "none"]:
        el = _minimal_element(
            type=ElementType.table,
            structure_status=status,
        )
        assert el.structure_status == status


def test_element_table_with_html_artifact():
    """Table element with html_artifact string."""
    html = "<table><tr><td>Cell</td></tr></table>"
    el = _minimal_element(
        type=ElementType.table,
        html_artifact=html,
    )
    assert el.html_artifact == html


def test_table_cell_with_span():
    """TableCell with row_span and column_span."""
    cell = TableCell(
        row=0,
        column=0,
        row_span=2,
        column_span=3,
        text="Merged cell",
    )
    assert cell.row_span == 2
    assert cell.column_span == 3
    assert cell.text == "Merged cell"


def test_table_cell_with_bbox():
    """TableCell with optional bbox."""
    bbox = BBox(x0=0.1, y0=0.2, x1=0.3, y1=0.4)
    cell = TableCell(
        row=0,
        column=0,
        bbox=bbox,
    )
    assert cell.bbox == bbox


def test_table_cell_without_bbox():
    """TableCell without bbox (None) is valid."""
    cell = TableCell(row=0, column=0, bbox=None)
    assert cell.bbox is None


# ---------------------------------------------------------------------------
# Parent/children relationships
# ---------------------------------------------------------------------------


def test_element_with_parent_id():
    """Element with parent_id reference."""
    el = _minimal_element(parent_id="parent_elem")
    assert el.parent_id == "parent_elem"


def test_element_without_parent_id():
    """Element without parent_id (None) is valid."""
    el = _minimal_element(parent_id=None)
    assert el.parent_id is None


def test_element_with_children_ids():
    """Element with children list of IDs."""
    el = _minimal_element(children=["child1", "child2", "child3"])
    assert el.children == ["child1", "child2", "child3"]


def test_element_parent_and_children_together():
    """Element can have both parent_id and children."""
    el = _minimal_element(
        parent_id="parent",
        children=["child1", "child2"],
    )
    assert el.parent_id == "parent"
    assert len(el.children) == 2


# ---------------------------------------------------------------------------
# ElementType enum
# ---------------------------------------------------------------------------


def test_all_element_types_are_valid():
    """All ElementType enum values produce valid elements."""
    for elem_type in ElementType:
        el = _minimal_element(type=elem_type)
        assert el.type == elem_type
        assert isinstance(el.type.value, str)


def test_element_type_unknown():
    """ElementType.unknown is a valid enum member."""
    el = _minimal_element(type=ElementType.unknown)
    assert el.type == ElementType.unknown
    assert el.type.value == "unknown"


def test_element_type_from_string():
    """Element accepts ElementType as string value."""
    el = Element(
        id="e1",
        type="paragraph",  # string, not enum
        reading_order=0,
        bbox=BBox(x0=0.0, y0=0.0, x1=0.5, y1=0.1),
        provenance=Provenance(engine="test", page_number=1),
    )
    assert el.type == ElementType.paragraph


def test_element_type_invalid_string_rejected():
    """Element with invalid type string is rejected."""
    with pytest.raises(ValidationError):
        Element(
            id="e1",
            type="invalid_type",
            reading_order=0,
            bbox=BBox(x0=0.0, y0=0.0, x1=0.5, y1=0.1),
            provenance=Provenance(engine="test", page_number=1),
        )


# ---------------------------------------------------------------------------
# Feature-flag off (OPENDOC_EXTRACT_SCHEMA)
# ---------------------------------------------------------------------------


def test_extract_schema_flag_off_no_kie(monkeypatch):
    """When OPENDOC_EXTRACT_SCHEMA is unset, _extract_kie returns None."""
    monkeypatch.delenv("OPENDOC_EXTRACT_SCHEMA", raising=False)
    from opendoc_ai.pipeline import _extract_kie

    doc = _minimal_document_with_element(_minimal_element())
    result = _extract_kie(doc)
    assert result is None


def test_extract_schema_flag_on_returns_dict_or_none(monkeypatch):
    """When OPENDOC_EXTRACT_SCHEMA is set, _extract_kie returns dict or None (guarded)."""
    monkeypatch.setenv("OPENDOC_EXTRACT_SCHEMA", "invoice")
    from opendoc_ai.pipeline import _extract_kie

    doc = _minimal_document_with_element(_minimal_element())
    result = _extract_kie(doc)
    # Result is either a dict (success) or None (exception caught)
    assert result is None or isinstance(result, dict)


# ---------------------------------------------------------------------------
# Error envelope shape (ValidationError.errors() structure)
# ---------------------------------------------------------------------------


def test_validation_error_produces_correct_envelope_shape():
    """Pydantic ValidationError.errors() has the expected structure."""
    with pytest.raises(ValidationError) as exc_info:
        Element(
            id="e1",
            type="invalid",
            reading_order=0,
            bbox=BBox(x0=0.0, y0=0.0, x1=0.5, y1=0.1),
            provenance=Provenance(engine="test", page_number=1),
        )

    errors = exc_info.value.errors()
    assert isinstance(errors, list)
    assert len(errors) > 0

    # Each error has 'loc', 'msg', 'type'
    for err in errors:
        assert "loc" in err
        assert "msg" in err
        assert "type" in err


def test_bbox_validation_error_structure():
    """BBox validation error has correct structure."""
    with pytest.raises(ValidationError) as exc_info:
        BBox(x0=0.5, y0=0.5, x1=0.3, y1=0.4)  # x1 < x0

    errors = exc_info.value.errors()
    assert len(errors) > 0
    # Error should mention the constraint
    assert any(
        "x1>=x0" in str(err) or "bbox" in str(err).lower() for err in errors
    )


def test_confidence_validation_error_structure():
    """Confidence validation error has correct structure."""
    with pytest.raises(ValidationError) as exc_info:
        Confidence(value=1.5)

    errors = exc_info.value.errors()
    assert len(errors) > 0
    # Error should mention the range
    assert any(
        "[0, 1]" in str(err) or "range" in str(err).lower() for err in errors
    )


# ---------------------------------------------------------------------------
# JSON serialization
# ---------------------------------------------------------------------------


def test_element_json_roundtrip():
    """Element survives JSON serialization roundtrip."""
    el = _minimal_element(
        text="Hóa đơn tiếng Việt",
        confidence=Confidence(value=0.95),
        attributes={"key": "value"},
    )
    json_str = el.model_dump_json()
    loaded = Element.model_validate_json(json_str)
    assert loaded == el
    assert loaded.text == el.text


def test_element_with_table_json_roundtrip():
    """Table element with cells survives JSON roundtrip."""
    cells = [
        TableCell(row=0, column=0, text="Cell 1"),
        TableCell(row=0, column=1, text="Cell 2"),
    ]
    el = _minimal_element(
        type=ElementType.table,
        cells=cells,
        row_count=1,
        column_count=2,
    )
    json_str = el.model_dump_json()
    loaded = Element.model_validate_json(json_str)
    assert loaded == el
    assert len(loaded.cells) == 2


def test_document_with_vietnamese_element_json_roundtrip():
    """Document with Vietnamese element text survives JSON roundtrip."""
    vn_text = "Tài liệu tiếng Việt với ký tự đặc biệt: @#$%"
    el = _minimal_element(text=vn_text)
    doc = _minimal_document_with_element(el)

    json_str = doc.model_dump_json()
    loaded = CanonicalDocument.model_validate_json(json_str)
    assert loaded.pages[0].elements[0].text == vn_text


# ---------------------------------------------------------------------------
# Coordinate space and origin
# ---------------------------------------------------------------------------


def test_bbox_normalized_coordinate_space():
    """BBox with normalized_0_1 coordinate space."""
    bbox = BBox(
        x0=0.0,
        y0=0.0,
        x1=1.0,
        y1=1.0,
        coordinate_space=CoordinateSpace.normalized_0_1,
    )
    assert bbox.coordinate_space == CoordinateSpace.normalized_0_1


def test_bbox_page_points_coordinate_space():
    """BBox with page_points_top_left coordinate space allows large values."""
    bbox = BBox(
        x0=0.0,
        y0=0.0,
        x1=595.0,
        y1=842.0,
        coordinate_space=CoordinateSpace.page_points_top_left,
    )
    assert bbox.coordinate_space == CoordinateSpace.page_points_top_left
    assert bbox.x1 == 595.0


def test_bbox_origin_top_left():
    """BBox with top_left origin."""
    bbox = BBox(
        x0=0.0,
        y0=0.0,
        x1=0.5,
        y1=0.5,
        origin=Origin.top_left,
    )
    assert bbox.origin == Origin.top_left


def test_bbox_as_tuple():
    """BBox.as_tuple() returns (x0, y0, x1, y1)."""
    bbox = BBox(x0=0.1, y0=0.2, x1=0.3, y1=0.4)
    assert bbox.as_tuple() == (0.1, 0.2, 0.3, 0.4)


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def test_provenance_minimal():
    """Provenance with only required fields."""
    prov = Provenance(engine="test-engine", page_number=1)
    assert prov.engine == "test-engine"
    assert prov.page_number == 1
    assert prov.model is None
    assert prov.source_region_id is None


def test_provenance_with_all_fields():
    """Provenance with all fields populated."""
    prov = Provenance(
        engine="ocr-engine",
        model="tesseract-5.0",
        page_number=3,
        source_region_id="region_abc",
    )
    assert prov.engine == "ocr-engine"
    assert prov.model == "tesseract-5.0"
    assert prov.page_number == 3
    assert prov.source_region_id == "region_abc"


# ---------------------------------------------------------------------------
# Page with multiple elements
# ---------------------------------------------------------------------------


def test_page_with_multiple_elements():
    """Page can contain multiple elements with different reading orders."""
    elements = [
        _minimal_element(id="e1", reading_order=0, text="First"),
        _minimal_element(id="e2", reading_order=1, text="Second"),
        _minimal_element(id="e3", reading_order=2, text="Third"),
    ]
    page = Page(
        page_number=1,
        width=595.0,
        height=842.0,
        elements=elements,
    )
    assert len(page.elements) == 3
    assert [el.reading_order for el in page.elements] == [0, 1, 2]


def test_page_with_empty_elements_list():
    """Page with empty elements list is valid."""
    page = Page(
        page_number=1,
        width=595.0,
        height=842.0,
        elements=[],
    )
    assert page.elements == []


def test_page_with_vietnamese_elements():
    """Page with Vietnamese text in multiple elements."""
    elements = [
        _minimal_element(id="e1", reading_order=0, text="Tiêu đề"),
        _minimal_element(id="e2", reading_order=1, text="Nội dung chính"),
        _minimal_element(id="e3", reading_order=2, text="Kết luận"),
    ]
    page = Page(
        page_number=1,
        width=595.0,
        height=842.0,
        elements=elements,
    )
    assert len(page.elements) == 3
    # Each label carries at least one Vietnamese diacritic character.
    assert all(any(ord(ch) > 0x1EA0 for ch in el.text) for el in page.elements)
