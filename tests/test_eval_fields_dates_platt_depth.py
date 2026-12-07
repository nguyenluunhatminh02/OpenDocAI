"""Depth tests for eval fields / dates / Platt (edge cases).

Complements (does not repeat) assertions already in:

* ``tests/test_eval_fields.py`` / ``tests/test_eval_fields_depth.py``
* ``tests/test_calibration.py`` / ``tests/test_critical_fix3_eval.py``
* ``tests/test_eval_benchmark_depth.py`` / ``tests/test_cli_eval_depth.py``

Covers:

* empty / non-string empty-ish inputs not asserted elsewhere;
* Vietnamese unicode on the date path (NFD, uppercase long form, spacing,
  ``đ`` letter behaviour, long form inside a full sentence);
* boundary values — calendar year limits, two-digit-year pivot, zero
  day/month, Platt at {0,1}, ``n_bins=1``, Brier at perfect extremes;
* feature-flag off — ``OPENDOC_LLM_PROVIDER`` unset keeps the whole
  fields+dates+Platt path offline;
* error envelope shape — ValueError message contract of the pure
  calibration validators (function-name prefix, index reporting).
"""

from __future__ import annotations

import math
import unicodedata

import pytest

from opendoc_ai.eval.calibration import (
    brier_score,
    calibrate_platt,
    expected_calibration_error,
    reliability_bins,
)
from opendoc_ai.eval.fields import field_scores, normalize_value
from opendoc_ai.eval.groundedness import evaluate_kie_run, grounded, hallucination_rate


# ---------------------------------------------------------------------------
# Empty input (angles not already asserted elsewhere)
# ---------------------------------------------------------------------------


class TestEmptyInputDepth:
    def test_normalize_non_string_falsy_values(self):
        """Non-string falsy inputs are stringified, not treated as ``""``.

        ``normalize_value(None)`` is ``""`` (covered elsewhere); ``False``
        and ``[]`` must survive ``str()`` instead of collapsing.
        """
        assert normalize_value(False) == "false"
        assert normalize_value([]) == "[]"
        assert normalize_value(0) == "0"

    def test_field_scores_both_empty_string_values_match(self):
        """Both sides present with ``""`` is an exact (and normalised) match.

        Distinct from the empty-vs-real-gold case already covered: here the
        key exists on both sides with identical blank values.
        """
        result = field_scores({"note": ""}, {"note": ""})
        detail = result["fields"]["note"]
        assert detail["exact_match"] is True
        assert detail["normalized_match"] is True
        assert detail["pred_normalized"] == ""
        assert detail["gold_normalized"] == ""
        assert result["micro"]["exact_match_rate"] == 1.0

    def test_field_scores_none_and_empty_together(self):
        """``None`` pred value vs empty-string gold still exact-matches."""
        result = field_scores({"a": None}, {"a": ""})
        assert result["fields"]["a"]["exact_match"] is True

    def test_grounded_nonempty_value_empty_evidence_false(self):
        """Non-empty value against empty evidence is ungrounded (not True)."""
        assert grounded("HD-001", []) is False
        assert grounded("2026-03-15", []) is False

    def test_hallucination_rate_empty_mapping_and_evidence(self):
        """No fields and no evidence → nothing to hallucinate → 0.0."""
        assert hallucination_rate({}, []) == 0.0
        assert hallucination_rate({}, ["any evidence"]) == 0.0

    def test_reliability_single_sample_conserves_count(self):
        """One sample still yields exactly ``n_bins`` entries, count sum 1."""
        bins = reliability_bins([0.42], [1.0], n_bins=10)
        assert len(bins) == 10
        assert sum(entry["count"] for entry in bins) == 1


# ---------------------------------------------------------------------------
# Vietnamese unicode on the date / fields path
# ---------------------------------------------------------------------------


class TestVietnameseUnicodeDates:
    def test_long_form_date_nfd_equals_nfc(self):
        """Decomposed Vietnamese long-form date normalises like composed."""
        phrase = "ngày 15 tháng 3 năm 2026"
        nfd = unicodedata.normalize("NFD", phrase)
        nfc = unicodedata.normalize("NFC", phrase)
        assert nfd != nfc  # code points really differ
        assert normalize_value(nfd) == "2026-03-15"
        assert normalize_value(nfd) == normalize_value(nfc)

    def test_long_form_date_uppercase(self):
        """Uppercase Vietnamese long form (with diacritics) still parses."""
        assert normalize_value("NGÀY 15 THÁNG 3 NĂM 2026") == "2026-03-15"

    def test_long_form_date_extra_whitespace(self):
        """Runs of spaces inside the long form are collapsed before parse."""
        assert normalize_value("ngày  15  tháng  3  năm  2026") == "2026-03-15"

    def test_long_form_date_inside_full_sentence(self):
        """Long form embedded in a diacritic-rich sentence still extracts."""
        text = "Hóa đơn phát hành ngày 15 tháng 3 năm 2026 tại Hà Nội"
        assert normalize_value(text) == "2026-03-15"

    def test_d_stroke_letter_not_stripped_as_diacritic(self):
        """``đ``/``Đ`` are base letters (not Mn marks): they survive fold.

        ``Đường`` must not collapse to ``Duong``; it folds to the same form
        as another ``Đường`` regardless of case.
        """
        assert normalize_value("Đường") == "đuong"
        assert normalize_value("Đường") != normalize_value("Duong")
        assert normalize_value("Đường") == normalize_value("đường")

    def test_field_scores_date_equivalence_under_vi_field_name(self):
        """Slash pred vs ISO gold under a Vietnamese key: normalised match."""
        result = field_scores(
            {"ngày_hóa_đơn": "15/03/2026"},
            {"ngày_hóa_đơn": "2026-03-15"},
        )
        detail = result["fields"]["ngày_hóa_đơn"]
        assert detail["exact_match"] is False
        assert detail["normalized_match"] is True
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_grounded_nfd_long_form_value_against_iso_evidence(self):
        """NFD long-form field value grounds against ISO evidence."""
        nfd = unicodedata.normalize("NFD", "ngày 15 tháng 3 năm 2026")
        assert grounded(nfd, ["Date: 2026-03-15"]) is True

    def test_evaluate_kie_vi_date_roundtrip_offline(self):
        """Full KIE report: slash pred matches ISO gold and is grounded."""
        report = evaluate_kie_run(
            {"d": "15/03/2026"},
            {"d": "2026-03-15"},
            ["ngày 15/03/2026"],
        )
        assert report["summary"]["micro_f1"] == 1.0
        assert report["summary"]["normalized_match_rate"] == 1.0
        assert report["summary"]["hallucination_rate"] == 0.0
        assert report["groundedness"]["d"] is True


# ---------------------------------------------------------------------------
# Boundary values
# ---------------------------------------------------------------------------


class TestBoundaryValues:
    # --- calendar year limits (fields.py: 1900 <= year <= 2199) ---

    def test_iso_year_lower_bound_accepted(self):
        assert normalize_value("1900-01-01") == "1900-01-01"

    def test_iso_year_upper_bound_accepted(self):
        assert normalize_value("2199-12-31") == "2199-12-31"

    def test_iso_year_below_range_falls_through(self):
        """1899 is outside the accepted window: not rewritten as a date."""
        assert normalize_value("1899-12-31") == "1899-12-31"

    def test_iso_year_above_range_falls_through(self):
        assert normalize_value("2200-01-01") == "2200-01-01"

    def test_slash_year_bounds(self):
        assert normalize_value("01/01/1900") == "1900-01-01"
        assert normalize_value("01/01/1899") == "01/01/1899"

    # --- two-digit year pivot ( <70 → 20xx, else 19xx ) ---

    def test_two_digit_year_pivot_69_is_20xx(self):
        assert normalize_value("15/03/69") == "2069-03-15"

    def test_two_digit_year_pivot_70_is_19xx(self):
        assert normalize_value("15/03/70") == "1970-03-15"

    # --- zero day / month rejected ---

    def test_zero_day_rejected(self):
        assert normalize_value("00/01/2026") == "00/01/2026"

    def test_zero_month_rejected(self):
        assert normalize_value("01/00/2026") == "01/00/2026"

    # --- Platt at the unit interval endpoints ---

    def test_platt_endpoints_strictly_inside_open_unit_interval(self):
        calibrator = calibrate_platt(
            [0.1, 0.5, 0.9] * 3, [0.0, 1.0, 0.0] * 3
        )
        low, high = calibrator(0.0), calibrator(1.0)
        assert 0.0 < low < 1.0
        assert 0.0 < high < 1.0
        assert math.isfinite(low) and math.isfinite(high)

    def test_platt_exposes_finite_intercept_and_slope(self):
        calibrator = calibrate_platt(
            [0.2, 0.4, 0.6, 0.8], [0.0, 0.0, 1.0, 1.0]
        )
        assert isinstance(calibrator.intercept, float)
        assert isinstance(calibrator.slope, float)
        assert math.isfinite(calibrator.intercept)
        assert math.isfinite(calibrator.slope)

    def test_platt_single_sample_fit_stays_finite(self):
        """One (confidence, outcome) pair must not diverge."""
        calibrator = calibrate_platt([0.5], [1.0])
        value = calibrator(0.5)
        assert math.isfinite(value)
        assert 0.0 < value < 1.0

    # --- reliability / ECE with the coarsest binning ---

    def test_reliability_n_bins_one_covers_unit_interval(self):
        bins = reliability_bins([0.0, 1.0], [1.0, 0.0], n_bins=1)
        assert len(bins) == 1
        assert bins[0]["bin_low"] == 0.0
        assert bins[0]["bin_high"] == 1.0
        assert bins[0]["count"] == 2
        # Both endpoints are inside the single closed bin.
        assert bins[0]["mean_confidence"] == pytest.approx(0.5)
        assert bins[0]["empirical_rate"] == pytest.approx(0.5)

    def test_ece_n_bins_one_on_matching_pair_is_zero(self):
        ece = expected_calibration_error([0.5], [0.5], n_bins=1)
        assert ece == pytest.approx(0.0, abs=1e-12)

    # --- Brier at perfect extremes ---

    def test_brier_perfect_zero_and_one_extremes(self):
        assert brier_score([0.0], [0.0]) == 0.0
        assert brier_score([1.0], [1.0]) == 0.0
        assert brier_score([0.0, 1.0], [0.0, 1.0]) == 0.0


# ---------------------------------------------------------------------------
# Feature-flag off (OPENDOC_LLM_PROVIDER unset)
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    def test_platt_and_dates_offline_without_llm_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Whole fields+dates+Platt path runs with the LLM flag deleted."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

        assert normalize_value("15/03/2026") == "2026-03-15"
        assert normalize_value("ngày 15 tháng 3 năm 2026") == "2026-03-15"

        scores = field_scores({"d": "15/03/2026"}, {"d": "2026-03-15"})
        assert scores["micro"]["normalized_match_rate"] == 1.0

        calibrator = calibrate_platt([0.2, 0.8] * 4, [0.0, 1.0] * 4)
        assert 0.0 < calibrator(0.5) < 1.0

        ece = expected_calibration_error([0.5, 0.5], [1.0, 0.0])
        assert 0.0 <= ece <= 1.0

        report = evaluate_kie_run(
            {"d": "15/03/2026"},
            {"d": "2026-03-15"},
            ["ngày 15/03/2026"],
        )
        assert report["summary"]["hallucination_rate"] == 0.0

    def test_calibration_validation_still_raises_offline(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Error contracts do not depend on the LLM feature flag either."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        with pytest.raises(ValueError, match="non-empty"):
            brier_score([], [])


# ---------------------------------------------------------------------------
# Error envelope shape (calibration ValueError contract)
# ---------------------------------------------------------------------------


class TestErrorEnvelopeShape:
    """Pure-function error envelope: ``{fn}: {detail}`` with index context."""

    def test_brier_empty_message_has_function_prefix(self):
        with pytest.raises(ValueError) as excinfo:
            brier_score([], [])
        message = str(excinfo.value)
        assert message.startswith("brier_score:")
        assert "non-empty" in message

    def test_brier_length_mismatch_reports_both_lengths(self):
        with pytest.raises(ValueError) as excinfo:
            brier_score([0.5], [1.0, 0.0])
        message = str(excinfo.value)
        assert message.startswith("brier_score:")
        assert "equal length" in message
        assert "(1 != 2)" in message

    def test_brier_probability_range_reports_index_and_bounds(self):
        with pytest.raises(ValueError) as excinfo:
            brier_score([0.5, 1.5], [1.0, 1.0])
        message = str(excinfo.value)
        assert "value at index 1" in message
        assert "[0, 1]" in message
        assert "1.5" in message

    def test_brier_outcome_range_reports_index_and_bounds(self):
        with pytest.raises(ValueError) as excinfo:
            brier_score([0.5], [1.5])
        message = str(excinfo.value)
        assert message.startswith("brier_score:")
        assert "outcome at index 0" in message
        assert "[0, 1]" in message

    def test_platt_length_mismatch_uses_calibrate_platt_prefix(self):
        with pytest.raises(ValueError) as excinfo:
            calibrate_platt([0.5, 0.6], [1.0])
        message = str(excinfo.value)
        assert message.startswith("calibrate_platt:")
        assert "equal length" in message
        assert "(2 != 1)" in message

    def test_platt_confidence_range_reports_calibrate_platt_prefix(self):
        with pytest.raises(ValueError) as excinfo:
            calibrate_platt([1.5], [1.0])
        message = str(excinfo.value)
        assert message.startswith("calibrate_platt:")
        assert "value at index 0" in message
        assert "[0, 1]" in message

    def test_calibrated_callable_non_numeric_message(self):
        calibrator = calibrate_platt([0.3, 0.7], [0.0, 1.0])
        with pytest.raises(ValueError) as excinfo:
            calibrator("abc")
        message = str(excinfo.value)
        assert message.startswith("confidence must be numeric")
        assert "'abc'" in message

    def test_calibrated_callable_non_finite_message(self):
        calibrator = calibrate_platt([0.3, 0.7], [0.0, 1.0])
        for bad in (float("inf"), float("nan")):
            with pytest.raises(ValueError) as excinfo:
                calibrator(bad)
            message = str(excinfo.value)
            assert message.startswith("confidence must be finite")

    def test_n_bins_message_names_the_parameter(self):
        with pytest.raises(ValueError) as excinfo:
            reliability_bins([0.5], [1.0], n_bins=0)
        message = str(excinfo.value)
        assert "n_bins" in message
        assert "positive integer" in message

    def test_ece_inherits_same_envelope_as_bins(self):
        """ECE validation shares the reliability_bins envelope wording."""
        with pytest.raises(ValueError) as excinfo:
            expected_calibration_error([], [])
        message = str(excinfo.value)
        assert message.startswith("expected_calibration_error:")
        assert "non-empty" in message

    def test_field_scores_non_mapping_raises_type_error(self):
        """Non-mapping inputs fail loudly (TypeError), not silent zeros."""
        with pytest.raises(TypeError):
            field_scores([1, 2], {})  # type: ignore[arg-type]
