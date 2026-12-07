"""Tests for rule-based document classification (Phase 3.4).

No network: only the rules path and the guarded LLM stub are exercised.
"""

from __future__ import annotations

import pytest

from opendoc_ai.classify import (
    DOC_TYPES,
    Classification,
    classify_document,
    classify_with_llm,
    persist_classification,
)

VIETNAMESE_INVOICE = """\
HÓA ĐƠN GIÁ TRỊ GIA TĂNG
Mã số thuế: 0123456789
Người bán: Công ty ABC
Số hóa đơn: 0000123
Tổng tiền: 1.500.000 VND
Thuế GTGT (10%): 150.000 VND
"""

ENGLISH_RECEIPT = """\
RECEIPT
Store #12 — Main Street
Date: 2026-01-05
Item A x2                 10.00
Item B x1                  5.00
Total                     15.00
Cash                      20.00
Change                     5.00
"""


def test_vietnamese_invoice_fixture():
    result = classify_document(VIETNAMESE_INVOICE, [])
    assert result.doc_type == "invoice"
    assert result.method == "rules"
    assert 0.0 <= result.confidence <= 1.0
    assert result.confidence > 0.0
    assert result.evidence


def test_english_receipt_fixture():
    result = classify_document(ENGLISH_RECEIPT, [])
    assert result.doc_type == "receipt"
    assert result.method == "rules"
    assert 0.0 <= result.confidence <= 1.0
    assert result.confidence > 0.0


def test_empty_text_is_other_with_low_confidence():
    result = classify_document("", [])
    assert result.doc_type == "other"
    assert result.confidence == 0.0
    assert result.method == "rules"


@pytest.mark.parametrize(
    "text",
    [
        "HÓA ĐƠN GTGT — công ty XYZ",  # accented
        "hoa don gtgt — cong ty XYZ",  # plain ASCII
        "Hoa Don GTGT — cong ty XYZ",  # mixed case, no diacritics
    ],
)
def test_diacritics_variants_all_match_invoice(text):
    result = classify_document(text, [])
    assert result.doc_type == "invoice"
    assert result.confidence > 0.0


def test_confidence_always_in_unit_interval():
    samples = [
        VIETNAMESE_INVOICE,
        ENGLISH_RECEIPT,
        "",
        "HỢP ĐỒNG mua bán số 09/2026",
        "Báo cáo thường niên 2025",
        "HÓA ĐƠN hợp đồng",  # deliberate tie
        "x" * 5000,
    ]
    for text in samples:
        result = classify_document(text, [])
        assert 0.0 <= result.confidence <= 1.0, text[:40]
        assert result.doc_type in DOC_TYPES


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("HỢP ĐỒNG hợp tác kinh doanh", "contract"),
        ("SERVICE CONTRACT — terms and conditions apply", "contract"),
        ("BÁO CÁO tài chính quý IV", "report"),
        ("Annual report for fiscal year 2025", "report"),
        ("ĐƠN ĐĂNG KÝ tham gia", "form"),
        ("REGISTRATION FORM — please complete all fields", "form"),
        ("CCCD số 012345678901", "id_card"),
        ("PASSPORT P1234567", "id_card"),
    ],
)
def test_other_doc_types(text, expected):
    result = classify_document(text, [])
    assert result.doc_type == expected
    assert result.confidence > 0.0


def test_tie_falls_back_to_other_with_low_confidence():
    # Equal weight for invoice and contract keywords -> ambiguous.
    result = classify_document("HÓA ĐƠN hợp đồng", [])
    assert result.doc_type == "other"
    assert result.confidence <= 0.35


def test_layout_signals_boost_table_density():
    text = "chi tiet hang hoa"  # no strong keyword of its own
    elements = [
        {"type": "table", "text": "sp | sl | gia"},
        {"type": "table_row", "text": "A | 2 | 100"},
        {"type": "table_row", "text": "B | 1 | 50"},
        {"type": "paragraph", "text": "cam on quy khach"},
    ]
    plain = classify_document(text, [])
    with_tables = classify_document(text, elements)
    assert with_tables.confidence >= plain.confidence
    assert any("table density" in e for e in with_tables.evidence)


def test_layout_signature_line_detected():
    elements = [{"type": "paragraph", "text": "Đại diện bên A: _________ (ký tên)"}]
    result = classify_document("điều khoản hợp đồng chung", elements)
    assert any("signature" in e for e in result.evidence)
    assert result.doc_type == "contract"


def test_classify_with_llm_requires_client():
    with pytest.raises(ValueError, match="OPENDOC_LLM_PROVIDER"):
        classify_with_llm(None, "any text")


def test_classify_with_llm_never_called_from_rules_path():
    """The rules path must not touch the LLM stub (no network by default)."""
    # Monkeypatch to fail loudly if the rules path ever calls it.
    import opendoc_ai.classify.document_class as dc

    original = dc.classify_with_llm

    def _boom(*_args, **_kwargs):
        raise AssertionError("rules path must not call classify_with_llm")

    dc.classify_with_llm = _boom
    try:
        result = classify_document(VIETNAMESE_INVOICE, [])
    finally:
        dc.classify_with_llm = original
    assert result.doc_type == "invoice"
    assert result.method == "rules"


def test_classify_with_llm_config_error_without_provider(monkeypatch):
    """With a dummy client but no OPENDOC_LLM_PROVIDER, raise a config error."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    from opendoc_ai.config import get_settings

    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="OPENDOC_LLM_PROVIDER"):
            classify_with_llm(object(), "text")
    finally:
        get_settings.cache_clear()


def test_persist_classification_roundtrip(isolated_env, make_run):
    from sqlalchemy import inspect

    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import DocumentClassification
    from opendoc_ai.db.session import get_engine

    init_db()
    table_names = inspect(get_engine()).get_table_names()
    if "document_classifications" not in table_names:
        pytest.skip("document_classifications table not created yet")

    make_run(run_id="run_cls_1", doc_id="doc_cls_1")
    result = classify_document(VIETNAMESE_INVOICE, [])

    with get_session() as session:
        row_id = persist_classification(
            session,
            document_id="doc_cls_1",
            run_id="run_cls_1",
            workspace_id="default",
            result=result,
        )
    assert row_id is not None

    with get_session() as session:
        row = session.get(DocumentClassification, row_id)
        assert row is not None
        assert row.document_id == "doc_cls_1"
        assert row.run_id == "run_cls_1"
        assert row.doc_type == "invoice"
        assert row.method == "rules"
        assert 0.0 <= row.confidence <= 1.0
        assert "invoice" in (row.evidence_json or "")


def test_classification_dataclass_clips_confidence():
    result = Classification(doc_type="invoice", confidence=1.7)
    assert result.confidence == 1.0
    result = Classification(doc_type="invoice", confidence=-0.2)
    assert result.confidence == 0.0
    result = Classification(doc_type="weird", confidence=0.5)
    assert result.doc_type == "other"
