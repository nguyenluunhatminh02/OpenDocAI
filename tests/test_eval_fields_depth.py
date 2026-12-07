"""Depth tests for field-level evaluation (Phase 3.7).

Covers edge cases the first pass missed:

* Empty / None inputs across all functions.
* Unicode and Vietnamese text (mixed scripts, combining characters).
* Numeric edge cases (negative, decimals, mixed separators).
* Date edge cases (invalid dates, two-digit years, various formats).
* Currency edge cases (multiple symbols, mixed formats).
* Whitespace edge cases (tabs, newlines, multiple spaces).
* Field scores: single field, all mismatched, partial matches.
* Groundedness: numeric equivalence in evidence, date equivalence in evidence.
* evaluate_kie_run: empty pred, empty gold, empty evidence.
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
# normalize_value — edge cases
# ---------------------------------------------------------------------------


class TestNormalizeValueDepth:
    """Edge cases for normalize_value not covered in the first pass."""

    def test_none_value(self):
        """None should normalize to empty string."""
        assert normalize_value(None) == ""

    def test_empty_string_value(self):
        """Empty string should normalize to empty string."""
        assert normalize_value("") == ""

    def test_whitespace_only(self):
        """Whitespace-only strings should normalize to empty string."""
        assert normalize_value("   ") == ""
        assert normalize_value("\t\n\r") == ""

    def test_tabs_and_newlines(self):
        """Tabs and newlines should be collapsed to single spaces."""
        assert normalize_value("foo\tbar\nbaz") == normalize_value("foo bar baz")

    def test_multiple_spaces(self):
        """Multiple consecutive spaces should collapse."""
        assert normalize_value("foo    bar") == normalize_value("foo bar")

    def test_leading_trailing_whitespace(self):
        """Leading and trailing whitespace should be stripped."""
        assert normalize_value("  foo  ") == normalize_value("foo")

    def test_vietnamese_mixed_case(self):
        """Vietnamese text with mixed case should match after normalization."""
        assert normalize_value("TỔNG CỘNG") == normalize_value("tổng cộng")
        assert normalize_value("Tổng Cộng") == normalize_value("TONG CONG")

    def test_vietnamese_complex_diacritics(self):
        """Complex Vietnamese diacritics should be stripped."""
        # "Giá" with multiple diacritic marks
        assert normalize_value("Giá") == normalize_value("Gia")
        assert normalize_value("Việt Nam") == normalize_value("Viet Nam")

    def test_unicode_combining_characters(self):
        """Unicode combining characters should be handled."""
        # e + combining acute accent = é
        text_with_combining = "é"  # é as e + combining accent
        text_precomposed = "é"
        # Both should normalize to the same thing
        assert normalize_value(text_with_combining) == normalize_value(text_precomposed)

    def test_negative_number(self):
        """Negative numbers should parse correctly."""
        assert normalize_value("-1000") == "-1000"
        assert normalize_value("-1.000") == "-1000"  # Vietnamese grouping

    def test_decimal_number(self):
        """Decimal numbers should parse correctly."""
        assert normalize_value("1.5") == "1.5"
        assert normalize_value("1,5") == "1.5"  # European decimal

    def test_mixed_separators(self):
        """Mixed thousands and decimal separators."""
        # 1,234.56 (English style)
        assert normalize_value("1,234.56") == "1234.56"
        # 1.234,56 (European style)
        assert normalize_value("1.234,56") == "1234.56"

    def test_currency_multiple_symbols(self):
        """Multiple currency symbols should be stripped."""
        assert normalize_value("$100") == "100"
        assert normalize_value("€100") == "100"
        assert normalize_value("100 VND") == "100"
        assert normalize_value("100₫") == "100"

    def test_currency_with_decimals(self):
        """Currency amounts with decimals."""
        assert normalize_value("$1,234.56") == "1234.56"
        assert normalize_value("1.234,56 €") == "1234.56"

    def test_date_invalid_month(self):
        """Invalid month should not parse as date."""
        # Month 13 is invalid
        result = normalize_value("13/01/2026")
        # Should fall through to non-date normalization
        assert result != "2026-13-01"

    def test_date_invalid_day(self):
        """Invalid day should not parse as date."""
        # Day 32 is invalid
        result = normalize_value("32/01/2026")
        # Should fall through to non-date normalization
        assert result != "2026-01-32"

    def test_date_two_digit_year(self):
        """Two-digit years should be expanded."""
        # Year < 70 => 2000s
        assert normalize_value("15/03/26") == "2026-03-15"
        # Year >= 70 => 1900s
        assert normalize_value("15/03/99") == "1999-03-15"

    def test_date_various_separators(self):
        """Dates with various separators should parse."""
        assert normalize_value("15-03-2026") == "2026-03-15"
        assert normalize_value("15.03.2026") == "2026-03-15"

    def test_identifier_not_parsed_as_number(self):
        """Identifiers like HD-001 should not be parsed as numbers."""
        result = normalize_value("HD-001")
        # Should remain as identifier (lowercased, diacritics stripped)
        assert result == "hd-001"

    def test_mixed_alphanumeric(self):
        """Mixed alphanumeric should not parse as number."""
        result = normalize_value("ABC123")
        # Should remain as string
        assert "abc123" in result or result == "abc123"


# ---------------------------------------------------------------------------
# field_scores — edge cases
# ---------------------------------------------------------------------------


class TestFieldScoresDepth:
    """Edge cases for field_scores not covered in the first pass."""

    def test_single_field_match(self):
        """Single field that matches exactly."""
        pred = {"field1": "value1"}
        gold = {"field1": "value1"}
        result = field_scores(pred, gold)
        assert result["micro"]["precision"] == 1.0
        assert result["micro"]["recall"] == 1.0
        assert result["micro"]["f1"] == 1.0
        assert result["fields"]["field1"]["exact_match"] is True

    def test_single_field_mismatch(self):
        """Single field that doesn't match."""
        pred = {"field1": "value1"}
        gold = {"field1": "value2"}
        result = field_scores(pred, gold)
        # Field is present in both, so presence P/R is 1.0
        assert result["micro"]["precision"] == 1.0
        assert result["micro"]["recall"] == 1.0
        # But exact_match is False
        assert result["fields"]["field1"]["exact_match"] is False
        assert result["micro"]["exact_match_rate"] == 0.0

    def test_all_fields_mismatch(self):
        """All fields present but values don't match."""
        pred = {"a": "1", "b": "2", "c": "3"}
        gold = {"a": "x", "b": "y", "c": "z"}
        result = field_scores(pred, gold)
        # All fields present in both
        assert result["micro"]["precision"] == 1.0
        assert result["micro"]["recall"] == 1.0
        # But no exact matches
        assert result["micro"]["exact_match_rate"] == 0.0

    def test_partial_overlap(self):
        """Some fields in both, some only in pred, some only in gold."""
        pred = {"a": "1", "b": "2", "c": "3"}
        gold = {"b": "2", "c": "wrong", "d": "4"}
        result = field_scores(pred, gold)
        # a: only in pred (FP)
        # b: in both, matches
        # c: in both, doesn't match
        # d: only in gold (FN)
        assert result["fields"]["a"]["pred_present"] is True
        assert result["fields"]["a"]["gold_present"] is False
        assert result["fields"]["b"]["exact_match"] is True
        assert result["fields"]["c"]["exact_match"] is False
        assert result["fields"]["d"]["pred_present"] is False
        assert result["fields"]["d"]["gold_present"] is True

    def test_none_values_in_pred(self):
        """None values in pred should be treated as empty strings."""
        pred = {"field1": None}
        gold = {"field1": "value1"}
        result = field_scores(pred, gold)
        assert result["fields"]["field1"]["pred_value"] == ""
        assert result["fields"]["field1"]["gold_value"] == "value1"

    def test_none_values_in_gold(self):
        """None values in gold should be treated as empty strings."""
        pred = {"field1": "value1"}
        gold = {"field1": None}
        result = field_scores(pred, gold)
        assert result["fields"]["field1"]["pred_value"] == "value1"
        assert result["fields"]["field1"]["gold_value"] == ""

    def test_none_values_both(self):
        """None values in both pred and gold should match."""
        pred = {"field1": None}
        gold = {"field1": None}
        result = field_scores(pred, gold)
        assert result["fields"]["field1"]["exact_match"] is True

    def test_normalized_values_stored(self):
        """Normalized values should be stored in field detail."""
        pred = {"field1": "1.100.000 VND"}
        gold = {"field1": "1100000"}
        result = field_scores(pred, gold)
        assert result["fields"]["field1"]["pred_normalized"] == "1100000"
        assert result["fields"]["field1"]["gold_normalized"] == "1100000"

    def test_macro_averaging(self):
        """Macro averaging should be mean of per-field rates."""
        pred = {"a": "1", "b": "2"}
        gold = {"a": "1", "b": "3"}
        result = field_scores(pred, gold)
        # a: exact match (1.0), b: no match (0.0)
        # Macro exact_match_rate = (1.0 + 0.0) / 2 = 0.5
        assert result["macro"]["exact_match_rate"] == 0.5

    def test_many_fields(self):
        """Many fields should be handled correctly."""
        pred = {f"field{i}": f"value{i}" for i in range(100)}
        gold = {f"field{i}": f"value{i}" for i in range(100)}
        result = field_scores(pred, gold)
        assert result["micro"]["f1"] == 1.0
        assert len(result["fields"]) == 100


# ---------------------------------------------------------------------------
# groundedness — edge cases
# ---------------------------------------------------------------------------


class TestGroundednessDepth:
    """Edge cases for groundedness not covered in the first pass."""

    def test_numeric_equivalence_in_evidence(self):
        """Numeric equivalence should work in evidence."""
        # Field has plain number, evidence has Vietnamese grouping
        assert grounded("1100000", ["Total: 1.100.000 VND"]) is True
        # Field has Vietnamese grouping, evidence has plain number
        assert grounded("1.100.000", ["Total: 1100000"]) is True

    def test_date_equivalence_in_evidence(self):
        """Date equivalence should work in evidence."""
        # Field has ISO date, evidence has slash format
        assert grounded("2026-03-15", ["Date: 15/03/2026"]) is True
        # Field has slash format, evidence has ISO
        assert grounded("15/03/2026", ["Date: 2026-03-15"]) is True

    def test_vietnamese_date_field_value(self):
        """Vietnamese long-form date as field value should match ISO in evidence."""
        assert grounded("ngày 15 tháng 3 năm 2026", ["Date: 2026-03-15"]) is True

    def test_vietnamese_date_field_value_vs_slash_evidence(self):
        """Vietnamese long-form date as field value should match slash format."""
        assert grounded("ngày 15 tháng 3 năm 2026", ["Date: 15/03/2026"]) is True

    def test_case_insensitive_grounding(self):
        """Grounding should be case-insensitive."""
        assert grounded("HD-001", ["Invoice hd-001"]) is True
        assert grounded("hd-001", ["Invoice HD-001"]) is True

    def test_whitespace_insensitive_grounding(self):
        """Grounding should be whitespace-insensitive."""
        assert grounded("foo bar", ["foo  bar"]) is True
        assert grounded("foo  bar", ["foo bar"]) is True

    def test_multiple_evidence_texts(self):
        """Should check all evidence texts."""
        # Value is in second evidence text
        assert grounded("HD-001", ["Some text", "Invoice HD-001"]) is True

    def test_empty_evidence_text_in_list(self):
        """Empty strings in evidence list should be ignored."""
        assert grounded("HD-001", ["", "Invoice HD-001", ""]) is True

    def test_none_in_evidence_list(self):
        """None in evidence list should be handled."""
        # grounded() filters out falsy evidence, so None is skipped
        assert grounded("HD-001", [None, "Invoice HD-001"]) is True

    def test_hallucination_rate_with_none_values(self):
        """None values should be skipped in hallucination_rate."""
        fields = {"a": "HD-001", "b": None, "c": "HALLUCINATED"}
        evidence = ["Invoice HD-001"]
        rate = hallucination_rate(fields, evidence)
        # Only 2 non-None fields: a (grounded), c (not grounded)
        # Rate = 1/2 = 0.5
        assert rate == pytest.approx(0.5)

    def test_hallucination_rate_with_empty_string_values(self):
        """Empty string values should be skipped in hallucination_rate."""
        fields = {"a": "HD-001", "b": "", "c": "HALLUCINATED"}
        evidence = ["Invoice HD-001"]
        rate = hallucination_rate(fields, evidence)
        # Only 2 non-empty fields: a (grounded), c (not grounded)
        # Rate = 1/2 = 0.5
        assert rate == pytest.approx(0.5)

    def test_hallucination_rate_all_grounded(self):
        """All fields grounded should return 0.0."""
        fields = {"a": "HD-001", "b": "1000"}
        evidence = ["Invoice HD-001, total 1.000"]
        rate = hallucination_rate(fields, evidence)
        assert rate == 0.0

    def test_hallucination_rate_none_grounded(self):
        """No fields grounded should return 1.0."""
        fields = {"a": "XYZ", "b": "ABC"}
        evidence = ["Invoice HD-001"]
        rate = hallucination_rate(fields, evidence)
        assert rate == 1.0


# ---------------------------------------------------------------------------
# evaluate_kie_run — edge cases
# ---------------------------------------------------------------------------


class TestEvaluateKieRunDepth:
    """Edge cases for evaluate_kie_run not covered in the first pass."""

    def test_empty_pred(self):
        """Empty pred should produce all FNs."""
        pred = {}
        gold = {"a": "1", "b": "2"}
        evidence = ["some evidence"]
        report = evaluate_kie_run(pred, gold, evidence)
        assert report["field_scores"]["micro"]["recall"] == 0.0
        assert report["field_scores"]["micro"]["precision"] == 0.0
        # No predicted fields, so no groundedness checks
        assert report["groundedness"] == {}
        assert report["hallucination_rate"] == 0.0

    def test_empty_gold(self):
        """Empty gold should produce all FPs."""
        pred = {"a": "1", "b": "2"}
        gold = {}
        evidence = ["some evidence"]
        report = evaluate_kie_run(pred, gold, evidence)
        assert report["field_scores"]["micro"]["precision"] == 0.0
        assert report["field_scores"]["micro"]["recall"] == 0.0
        # Predicted fields are checked for groundedness
        assert "a" in report["groundedness"]
        assert "b" in report["groundedness"]

    def test_empty_evidence(self):
        """Empty evidence should mark all non-empty fields as ungrounded."""
        pred = {"a": "1", "b": "2"}
        gold = {"a": "1", "b": "2"}
        evidence = []
        report = evaluate_kie_run(pred, gold, evidence)
        # Fields match, so field_scores are good
        assert report["field_scores"]["micro"]["f1"] == 1.0
        # But no evidence, so all fields are ungrounded
        assert report["groundedness"]["a"] is False
        assert report["groundedness"]["b"] is False
        assert report["hallucination_rate"] == 1.0

    def test_summary_structure(self):
        """Summary should have expected keys."""
        pred = {"a": "1"}
        gold = {"a": "1"}
        evidence = ["evidence with 1"]
        report = evaluate_kie_run(pred, gold, evidence)
        assert "micro_f1" in report["summary"]
        assert "normalized_match_rate" in report["summary"]
        assert "hallucination_rate" in report["summary"]
        assert "field_count" in report["summary"]
        assert report["summary"]["field_count"] == 1

    def test_mixed_groundedness(self):
        """Some fields grounded, some not."""
        pred = {"a": "HD-001", "b": "HALLUCINATED"}
        gold = {"a": "HD-001", "b": "HALLUCINATED"}
        evidence = ["Invoice HD-001"]
        report = evaluate_kie_run(pred, gold, evidence)
        assert report["groundedness"]["a"] is True
        assert report["groundedness"]["b"] is False
        assert report["hallucination_rate"] == pytest.approx(0.5)

    def test_normalized_match_in_report(self):
        """Normalized matches should be reflected in report."""
        pred = {"total": "1.100.000 VND"}
        gold = {"total": "1100000"}
        evidence = ["Total: 1.100.000 VND"]
        report = evaluate_kie_run(pred, gold, evidence)
        assert report["field_scores"]["fields"]["total"]["normalized_match"] is True
        assert report["field_scores"]["micro"]["normalized_match_rate"] == 1.0

    def test_field_count_in_summary(self):
        """Field count should match number of fields in detail."""
        pred = {"a": "1", "b": "2", "c": "3"}
        gold = {"a": "1", "b": "2"}
        evidence = ["evidence"]
        report = evaluate_kie_run(pred, gold, evidence)
        # 3 fields total (a, b in both; c only in pred)
        assert report["summary"]["field_count"] == 3
