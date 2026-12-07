"""Regression tests for the critical eval fixes (fields.py / calibration.py).

Covers:

* Vietnamese thousands grouping no longer swallows 3-digit decimal
  fractions (``0.085`` stays ``0.085``, ``1.085`` stays ``1.085``) while
  real grouping still works (``1.500`` -> ``1500``).
* Impossible calendar dates (``31/02/2024``, ``2024-02-31``) are rejected
  on both the slash and ISO paths.
* Platt scaling uses the original negative-class target ``1 / (N- + 2)``
  so an all-failure set maps toward 0, not toward ~0.83.
"""

from __future__ import annotations

import math

from opendoc_ai.eval.calibration import calibrate_platt
from opendoc_ai.eval.fields import normalize_value


# ---------------------------------------------------------------------------
# A) Thousands-separator vs decimal fraction
# ---------------------------------------------------------------------------


class TestNumberGroupingRule:
    def test_leading_zero_whole_stays_decimal(self):
        """``0.085`` must not collapse to 85 via the grouping path."""
        assert normalize_value("0.085") == "0.085"

    def test_three_digit_group_is_thousands(self):
        """``1.500`` (no leading zeros) is Vietnamese grouped thousands."""
        assert normalize_value("1.500") == "1500"

    def test_fraction_starting_with_zero_stays_decimal(self):
        """``1.085`` has a zero-leading fraction -> decimal, not 1085."""
        assert normalize_value("1.085") == "1.085"

    def test_all_zero_group_still_thousands(self):
        """``-1.000`` is unambiguously grouped thousands -> -1000."""
        assert normalize_value("-1.000") == "-1000"

    def test_multi_group_grouping_unchanged(self):
        """Full Vietnamese amounts with multiple groups still normalise."""
        assert normalize_value("1.100.000 VND") == "1100000"
        assert normalize_value("1.500.000 ₫") == "1500000"

    def test_comma_variants_follow_same_rule(self):
        assert normalize_value("0,085") == "0.085"
        assert normalize_value("1,500") == "1500"
        assert normalize_value("1,085") == "1.085"

    def test_plain_decimals_unchanged(self):
        assert normalize_value("1.5") == "1.5"
        assert normalize_value("1,5") == "1.5"


# ---------------------------------------------------------------------------
# B) Impossible dates rejected
# ---------------------------------------------------------------------------


class TestImpossibleDateRejected:
    def test_slash_path_rejects_impossible_date(self):
        """31/02/2024 must not normalise to the non-existent 2024-02-31."""
        assert normalize_value("31/02/2024") != "2024-02-31"

    def test_slash_path_accepts_real_date(self):
        assert normalize_value("29/02/2024") == "2024-02-29"
        assert normalize_value("15/03/2026") == "2026-03-15"

    def test_iso_path_rejects_impossible_date(self):
        """A non-existent ISO date must not be extracted as a date."""
        assert normalize_value("issued 2024-02-31") != "2024-02-31"

    def test_iso_path_rejects_non_leap_feb_29(self):
        assert normalize_value("issued 2023-02-29") != "2023-02-29"

    def test_iso_path_accepts_leap_day(self):
        assert normalize_value("issued 2024-02-29") == "2024-02-29"

    def test_vietnamese_long_form_rejects_impossible_date(self):
        assert normalize_value("ngày 31 tháng 2 năm 2024") != "2024-02-31"
        assert normalize_value("ngày 29 tháng 2 năm 2024") == "2024-02-29"

    def test_out_of_range_fields_still_rejected(self):
        assert normalize_value("32/01/2026") != "2026-01-32"
        assert normalize_value("13/01/2026") != "2026-13-01"


# ---------------------------------------------------------------------------
# C) Platt negative-class target
# ---------------------------------------------------------------------------


class TestPlattNegativeClassTarget:
    def test_all_negative_outcomes_map_toward_zero(self):
        """Regression: 1/(N- + 2), not (N- + 1)/(N- + 2).

        With four all-failure samples the target is 1/6, so a high raw
        confidence must calibrate to a small probability (well below 0.2),
        not toward ~0.83.
        """
        calibrator = calibrate_platt([0.9, 0.8, 0.7, 0.95], [0, 0, 0, 0])
        value = calibrator(0.95)
        assert math.isfinite(value)
        assert value < 0.2

    def test_all_negative_targets_smoothing_value(self):
        """The fitted target for N-=4 is 1/6 ≈ 0.1667."""
        calibrator = calibrate_platt([0.9, 0.8, 0.7, 0.95], [0, 0, 0, 0])
        # The fit is (near-)constant at the smoothed target because the
        # slope collapses to 0 when every outcome shares the same target.
        assert calibrator(0.5) == pytest_approx(1.0 / 6.0, abs=0.05)
        assert calibrator(0.95) == pytest_approx(1.0 / 6.0, abs=0.05)

    def test_all_positive_outcomes_still_map_high(self):
        """The positive-class side keeps the original (N+ + 1)/(N+ + 2)."""
        calibrator = calibrate_platt([0.9, 0.8, 0.7, 0.95], [1, 1, 1, 1])
        assert calibrator(0.95) > 0.5
        assert math.isfinite(calibrator(0.95))


def pytest_approx(value: float, abs: float) -> object:  # noqa: A002
    """Local import shim so the file works without a top-level pytest import."""
    import pytest

    return pytest.approx(value, abs=abs)
