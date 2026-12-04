"""Tests for rule-based Key Information Extraction.

Covers the three contract points the task specifies:

1. Extracting an invoice number, date and total from a Vietnamese-ish string.
2. A missing required field returns ``not_found`` (never a fabricated guess).
3. Evidence carries ``page``, ``element_id`` and ``char_span``.
"""

from __future__ import annotations

import pytest

from opendoc_ai.extraction.kie import (
    STATUS_FOUND,
    STATUS_NOT_FOUND,
    extract_fields,
    extract_invoice_fields,
)
from opendoc_ai.extraction.schema import (
    DEFAULT_INVOICE_SCHEMA,
    FieldSpec,
    normalize_currency,
    normalize_date,
    normalize_number,
    normalize_vendor,
)


# ---------------------------------------------------------------------------
# Normalizer unit tests
# ---------------------------------------------------------------------------


def test_normalize_date_vietnamese_long_form():
    assert normalize_date("ngày 15 tháng 3 năm 2026") == "2026-03-15"


def test_normalize_date_iso_and_slash():
    assert normalize_date("2026-03-15") == "2026-03-15"
    assert normalize_date("15/03/2026") == "2026-03-15"


def test_normalize_date_invalid_raises():
    with pytest.raises(ValueError):
        normalize_date("không phải ngày")


def test_normalize_number_vietnamese_grouping():
    assert normalize_number("1.234.567") == 1234567
    assert normalize_number("12.500") == 12500  # Vietnamese style
    assert normalize_number("1,234,567.89") == 1234567.89


def test_normalize_number_with_currency_symbol():
    assert normalize_number("1.500.000 ₫") == 1500000


def test_normalize_currency_symbols_and_words():
    assert normalize_currency("₫") == "VND"
    assert normalize_currency("VND") == "VND"
    assert normalize_currency("$") == "USD"
    assert normalize_currency("EUR") == "EUR"


def test_normalize_vendor_strips_label():
    assert normalize_vendor("Nhà cung cấp: Công ty ABC") == "Công ty ABC"
    assert normalize_vendor("Công ty TNHH MTV XYZ") == "Công ty TNHH MTV XYZ"


# ---------------------------------------------------------------------------
# FieldSpec validation
# ---------------------------------------------------------------------------


def test_field_spec_rejects_empty_name():
    with pytest.raises(ValueError):
        FieldSpec(name="", pattern=r"\d+")


def test_field_spec_rejects_invalid_regex():
    with pytest.raises(ValueError):
        FieldSpec(name="bad", pattern=r"(?P<value>[unclosed")


# ---------------------------------------------------------------------------
# Extraction from a Vietnamese-ish invoice string
# ---------------------------------------------------------------------------


SAMPLE_INVOICE = """
HÓA ĐƠN GIÁ TRỊ GIA TĂNG
Số hóa đơn: HD-2026/00123
Ngày lập hóa đơn: ngày 15 tháng 3 năm 2026
Nhà cung cấp: Công ty TNHH Công Nghệ Alpha

Hàng hóa:
- Dịch vụ tư vấn phần mềm

Tạm tính: 10.000.000
Thuế GTGT (10%): 1.000.000
Tổng cộng: 11.000.000
"""


def test_extract_invoice_number():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    assert result["invoice_number"]["status"] == STATUS_FOUND
    assert result["invoice_number"]["value"] == "HD-2026/00123"


def test_extract_invoice_date_normalized_to_iso():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    assert result["invoice_date"]["status"] == STATUS_FOUND
    assert result["invoice_date"]["value"] == "2026-03-15"


def test_extract_invoice_total_normalized():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    assert result["total"]["status"] == STATUS_FOUND
    assert result["total"]["value"] == 11000000


def test_extract_vendor_name_cleaned():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    assert result["vendor_name"]["status"] == STATUS_FOUND
    assert "Alpha" in result["vendor_name"]["value"]
    assert "Nhà cung cấp" not in result["vendor_name"]["value"]


def test_extract_subtotal_and_tax():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    assert result["subtotal"]["value"] == 10000000
    assert result["tax"]["value"] == 1000000


# ---------------------------------------------------------------------------
# Missing fields must return not_found, never a guess
# ---------------------------------------------------------------------------


def test_missing_field_returns_not_found():
    empty_text = "Đây là một đoạn văn bản không chứa thông tin hóa đơn."
    result = extract_invoice_fields(empty_text)
    for name in ("invoice_number", "invoice_date", "total"):
        assert result[name]["status"] == STATUS_NOT_FOUND
        assert result[name]["value"] is None
        assert result[name]["evidence"] is None


def test_partial_invoice_keeps_missing_fields_not_found():
    partial = "Số hóa đơn: INV-999\nKhông có ngày, không có tổng."
    result = extract_invoice_fields(partial)
    assert result["invoice_number"]["status"] == STATUS_FOUND
    assert result["invoice_date"]["status"] == STATUS_NOT_FOUND
    assert result["invoice_date"]["value"] is None
    assert result["total"]["status"] == STATUS_NOT_FOUND


# ---------------------------------------------------------------------------
# Evidence structure
# ---------------------------------------------------------------------------


def test_evidence_carries_page_and_char_span():
    result = extract_invoice_fields(SAMPLE_INVOICE)
    evidence = result["invoice_number"]["evidence"]
    assert evidence is not None
    assert "page" in evidence
    assert "element_id" in evidence
    span = evidence["char_span"]
    assert isinstance(span, dict)
    assert span["start"] >= 0
    assert span["end"] > span["start"]
    # The span must point at the actual invoice number in the source text.
    assert SAMPLE_INVOICE[span["start"]:span["end"]] == "HD-2026/00123"


def test_extract_fields_with_custom_schema():
    custom = (
        FieldSpec("order_id", r"Order\s*#\s*(?P<value>\d+)", required=True),
        FieldSpec("missing", r"NEVER_MATCH_ANYTHING_(?P<value>xyz)", required=False),
    )
    result = extract_fields("Order # 4242 is confirmed.", custom)
    assert result["order_id"]["status"] == STATUS_FOUND
    assert result["order_id"]["value"] == "4242"
    assert result["missing"]["status"] == STATUS_NOT_FOUND


def test_default_invoice_schema_has_seven_fields():
    names = {spec.name for spec in DEFAULT_INVOICE_SCHEMA}
    assert names == {
        "invoice_number",
        "invoice_date",
        "vendor_name",
        "currency",
        "subtotal",
        "tax",
        "total",
    }
