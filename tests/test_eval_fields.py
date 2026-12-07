"""Tests for field-level evaluation (Phase 3.7).

Covers:

* Exact match.
* Normalised match with diacritics.
* Currency equivalence (``1.100.000 VND`` ~ ``1100000``).
* Date equivalence (``dd/mm/yyyy`` ~ ``yyyy-mm-dd``).
* Hallucinated value -> ``grounded`` returns ``False``.
* Empty gold handling.
"""

from __future__ import annotations

import pytest

from opendoc_ai.eval.fields import field_scores, normalize_value
from opendoc_ai.eval.groundedness import (
    evaluate_kie_run,
    grounded,
    hallucination_rate,
)


# ---------------------------------------------------------------------------
# normalize_value
# ---------------------------------------------------------------------------


class TestNormalizeValue:
    def test_exact_match(self):
        assert normalize_value("Hello World") == normalize_value("Hello World")

    def test_case_insensitive(self):
        assert normalize_value("ABC") == normalize_value("abc")

    def test_whitespace_collapse(self):
        assert normalize_value("  foo   bar  ") == normalize_value("foo bar")

    def test_diacritics_removed(self):
        # Vietnamese: "Tổng" vs "Tong" should match after normalisation.
        assert normalize_value("Tổng") == normalize_value("Tong")

    def test_currency_vietnamese_grouping(self):
        # 1.100.000 VND (Vietnamese thousands separators) == 1100000
        assert normalize_value("1.100.000 VND") == normalize_value("1100000")

    def test_currency_symbol(self):
        assert normalize_value("1.500.000 ₫") == normalize_value("1500000")

    def test_date_slash_to_iso(self):
        # dd/mm/yyyy -> yyyy-mm-dd
        assert normalize_value("15/03/2026") == normalize_value("2026-03-15")

    def test_date_iso_stable(self):
        assert normalize_value("2026-03-15") == "2026-03-15"

    def test_date_vietnamese_long_form(self):
        # "ngày 15 tháng 3 năm 2026" -> 2026-03-15
        assert normalize_value("ngày 15 tháng 3 năm 2026") == "2026-03-15"

    def test_none_returns_empty(self):
        assert normalize_value(None) == ""

    def test_empty_string(self):
        assert normalize_value("") == ""


# ---------------------------------------------------------------------------
# field_scores
# ---------------------------------------------------------------------------


class TestFieldScores:
    def test_exact_match_all(self):
        pred = {"invoice_number": "HD-001", "total": "1000000"}
        gold = {"invoice_number": "HD-001", "total": "1000000"}
        result = field_scores(pred, gold)
        assert result["micro"]["exact_match_rate"] == 1.0
        assert result["micro"]["f1"] == 1.0
        assert result["macro"]["f1"] == 1.0

    def test_normalized_match_diacritics(self):
        pred = {"vendor": "Tong cong"}
        gold = {"vendor": "Tổng công"}
        result = field_scores(pred, gold)
        assert result["fields"]["vendor"]["exact_match"] is False
        assert result["fields"]["vendor"]["normalized_match"] is True
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_currency_equivalence(self):
        pred = {"total": "1.100.000 VND"}
        gold = {"total": "1100000"}
        result = field_scores(pred, gold)
        assert result["fields"]["total"]["normalized_match"] is True
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_date_equivalence(self):
        pred = {"date": "15/03/2026"}
        gold = {"date": "2026-03-15"}
        result = field_scores(pred, gold)
        assert result["fields"]["date"]["normalized_match"] is True
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_missing_pred_is_fn(self):
        pred = {}
        gold = {"invoice_number": "HD-001", "total": "100"}
        result = field_scores(pred, gold)
        assert result["micro"]["recall"] == 0.0
        assert result["micro"]["precision"] == 0.0
        assert result["fields"]["invoice_number"]["pred_present"] is False
        assert result["fields"]["invoice_number"]["gold_present"] is True

    def test_extra_pred_is_fp(self):
        pred = {"invoice_number": "HD-001", "phantom": "xyz"}
        gold = {"invoice_number": "HD-001"}
        result = field_scores(pred, gold)
        assert result["fields"]["phantom"]["pred_present"] is True
        assert result["fields"]["phantom"]["gold_present"] is False
        # Precision should be < 1 because of the extra field.
        assert result["micro"]["precision"] < 1.0
        assert result["micro"]["recall"] == 1.0

    def test_empty_gold(self):
        pred = {"a": "1", "b": "2"}
        gold = {}
        result = field_scores(pred, gold)
        # All predictions are FP; no gold fields to recall.
        assert result["micro"]["precision"] == 0.0
        # Recall is 0/0 => 0.0 by convention.
        assert result["micro"]["recall"] == 0.0

    def test_both_empty(self):
        result = field_scores({}, {})
        assert result["micro"]["f1"] == 0.0
        assert result["macro"]["f1"] == 0.0


# ---------------------------------------------------------------------------
# groundedness
# ---------------------------------------------------------------------------


class TestGroundedness:
    def test_grounded_substring(self):
        assert grounded("HD-001", ["Invoice HD-001 dated 2026"]) is True

    def test_ground_normalised_diacritics(self):
        # Evidence has diacritics, field value does not (or vice versa).
        assert grounded("Tong", ["Tổng giá trị"]) is True

    def test_hallucinated_value_not_grounded(self):
        assert grounded("XYZ-999", ["Invoice HD-001 dated 2026"]) is False

    def test_empty_value_is_grounded(self):
        assert grounded("", ["some evidence"]) is True
        assert grounded(None, ["some evidence"]) is True

    def test_empty_evidence_not_grounded(self):
        assert grounded("something", []) is False
        assert grounded("something", [""]) is False

    def test_hallucination_rate(self):
        fields = {"a": "HD-001", "b": "HALLUCINATED"}
        evidence = ["Invoice HD-001 dated 2026"]
        rate = hallucination_rate(fields, evidence)
        # 1 out of 2 non-empty fields is ungrounded.
        assert rate == pytest.approx(0.5)

    def test_hallucination_rate_empty(self):
        assert hallucination_rate({}, ["evidence"]) == 0.0


# ---------------------------------------------------------------------------
# evaluate_kie_run
# ---------------------------------------------------------------------------


class TestEvaluateKieRun:
    def test_full_report(self):
        pred = {"invoice_number": "HD-001", "total": "1.100.000 VND"}
        gold = {"invoice_number": "HD-001", "total": "1100000"}
        evidence = ["Invoice HD-001, total 1.100.000 VND"]
        report = evaluate_kie_run(pred, gold, evidence)

        assert "field_scores" in report
        assert "groundedness" in report
        assert "hallucination_rate" in report
        assert "summary" in report

        # Both fields should be grounded.
        assert report["groundedness"]["invoice_number"] is True
        assert report["groundedness"]["total"] is True
        assert report["hallucination_rate"] == 0.0

        # Normalized match should be 1.0 (currency equivalence).
        assert report["field_scores"]["micro"]["normalized_match_rate"] == 1.0

    def test_hallucinated_field_in_report(self):
        pred = {"invoice_number": "HD-001", "vendor": "MADE-UP-COMPANY"}
        gold = {"invoice_number": "HD-001"}
        evidence = ["Invoice HD-001 dated 2026"]
        report = evaluate_kie_run(pred, gold, evidence)

        assert report["groundedness"]["invoice_number"] is True
        assert report["groundedness"]["vendor"] is False
        assert report["hallucination_rate"] == pytest.approx(0.5)
