"""Tests for confidence calibration metrics (calibration.py).

Covers the required properties: perfect calibration gives ECE near 0,
overconfident sets give high ECE, reliability-bin edges are correct, and
Platt scaling reduces ECE on miscalibrated input.  Pure-function tests only
— no I/O.
"""

from __future__ import annotations

import math

import pytest

from opendoc_ai.eval.calibration import (
    brier_score,
    calibrate_platt,
    expected_calibration_error,
    reliability_bins,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _perfectly_calibrated_set() -> tuple[list[float], list[float]]:
    """Confidences whose empirical rate in each bin equals the mean confidence.

    With n_bins=5 the bins are [0, .2), [.2, .4), [.4, .6), [.6, .8), [.8, 1].
    Each group sits at a confidence equal to its positive rate, so every bin
    has mean_confidence == empirical_rate exactly.
    """
    confidences: list[float] = []
    outcomes: list[float] = []
    for confidence, positives in (
        (0.10, 1),
        (0.30, 3),
        (0.50, 5),
        (0.70, 7),
        (0.90, 9),
    ):
        confidences.extend([confidence] * 10)
        outcomes.extend([1.0] * positives + [0.0] * (10 - positives))
    return confidences, outcomes


def _overconfident_set() -> tuple[list[float], list[float]]:
    """High confidences paired with mostly-fail outcomes (classic overconfidence)."""
    confidences = [0.95] * 100
    outcomes = [1.0] * 10 + [0.0] * 90  # empirical rate 0.10 vs claimed 0.95
    return confidences, outcomes


# ---------------------------------------------------------------------------
# Brier score
# ---------------------------------------------------------------------------


class TestBrierScore:
    def test_perfect_predictions_zero(self):
        """Predicting the outcome exactly gives Brier = 0."""
        assert brier_score([1.0, 0.0, 1.0, 0.0], [1.0, 0.0, 1.0, 0.0]) == 0.0

    def test_completely_wrong_is_one(self):
        """Complementary probabilities give Brier = 1."""
        assert brier_score([1.0, 0.0], [0.0, 1.0]) == pytest.approx(1.0)

    def test_known_value(self):
        """BS = mean((p - y)^2) on a small hand-computed example."""
        # (0.9-1)^2 = 0.01; (0.2-0)^2 = 0.04 -> mean 0.025
        score = brier_score([0.9, 0.2], [1.0, 0.0])
        assert score == pytest.approx(0.025)

    def test_soft_outcomes_allowed(self):
        """Fractional outcomes in [0, 1] are accepted."""
        score = brier_score([0.5], [0.5])
        assert score == 0.0

    def test_empty_raises(self):
        with pytest.raises(ValueError):
            brier_score([], [])

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError, match="equal length"):
            brier_score([0.5, 0.5], [1.0])

    def test_out_of_range_raises(self):
        with pytest.raises(ValueError, match=r"\[0, 1\]"):
            brier_score([1.5], [1.0])


# ---------------------------------------------------------------------------
# Reliability bins
# ---------------------------------------------------------------------------


class TestReliabilityBins:
    def test_default_edges_are_deciles(self):
        """n_bins=10 produces edges 0.0, 0.1, ..., 1.0."""
        bins = reliability_bins([0.5], [1.0])
        assert len(bins) == 10
        for i, entry in enumerate(bins):
            assert entry["bin_low"] == pytest.approx(i / 10)
            assert entry["bin_high"] == pytest.approx((i + 1) / 10)

    def test_edges_are_contiguous_and_cover_unit_interval(self):
        """Each bin's high edge equals the next bin's low edge."""
        bins = reliability_bins([0.0, 1.0], [0.0, 1.0], n_bins=4)
        assert len(bins) == 4
        assert bins[0]["bin_low"] == 0.0
        assert bins[-1]["bin_high"] == 1.0
        for left, right in zip(bins, bins[1:]):
            assert left["bin_high"] == right["bin_low"]

    def test_boundary_assignment_left_closed_right_open(self):
        """0.1 goes to [0.1, 0.2), not [0.0, 0.1); 1.0 lands in the last bin."""
        confidences = [0.1, 0.2, 0.99, 1.0]
        outcomes = [0.0, 0.0, 0.0, 1.0]
        bins = reliability_bins(confidences, outcomes, n_bins=10)

        assert bins[0]["count"] == 0          # nothing in [0.0, 0.1)
        assert bins[1]["count"] == 1          # 0.1 -> [0.1, 0.2)
        assert bins[1]["mean_confidence"] == pytest.approx(0.1)
        assert bins[2]["count"] == 1          # 0.2 -> [0.2, 0.3)
        assert bins[9]["count"] == 2          # 0.99 and 1.0 -> [0.9, 1.0]
        assert bins[9]["mean_confidence"] == pytest.approx((0.99 + 1.0) / 2)
        assert bins[9]["empirical_rate"] == pytest.approx(0.5)

    def test_lower_edge_belongs_to_bin(self):
        """A confidence exactly on a low edge lands in that bin."""
        bins = reliability_bins([0.0], [1.0], n_bins=5)
        assert bins[0]["count"] == 1
        assert bins[0]["empirical_rate"] == 1.0
        for entry in bins[1:]:
            assert entry["count"] == 0

    def test_mean_confidence_and_empirical_rate(self):
        """Bin statistics aggregate the samples that fall into them."""
        confidences = [0.15, 0.25, 0.35]
        outcomes = [1.0, 0.0, 1.0]
        bins = reliability_bins(confidences, outcomes, n_bins=10)

        second = bins[1]  # [0.1, 0.2)
        assert second["count"] == 1
        assert second["mean_confidence"] == pytest.approx(0.15)
        assert second["empirical_rate"] == 1.0

        third = bins[2]  # [0.2, 0.3)
        assert third["count"] == 1
        assert third["mean_confidence"] == pytest.approx(0.25)
        assert third["empirical_rate"] == 0.0

        fourth = bins[3]  # [0.3, 0.4)
        assert fourth["count"] == 1
        assert fourth["mean_confidence"] == pytest.approx(0.35)
        assert fourth["empirical_rate"] == 1.0

    def test_empty_bins_report_zero_statistics(self):
        bins = reliability_bins([0.05], [1.0], n_bins=10)
        empty = [e for e in bins if e["count"] == 0]
        assert len(empty) == 9
        for entry in empty:
            assert entry["mean_confidence"] == 0.0
            assert entry["empirical_rate"] == 0.0

    def test_total_count_conserved(self):
        confidences = [0.05, 0.45, 0.75, 1.0]
        bins = reliability_bins(confidences, [1.0, 1.0, 0.0, 1.0], n_bins=10)
        assert sum(entry["count"] for entry in bins) == len(confidences)

    def test_custom_n_bins(self):
        bins = reliability_bins([0.4], [1.0], n_bins=2)
        assert len(bins) == 2
        assert bins[0]["bin_high"] == pytest.approx(0.5)
        assert bins[0]["count"] == 1

    def test_invalid_n_bins_raises(self):
        with pytest.raises(ValueError, match="n_bins"):
            reliability_bins([0.5], [1.0], n_bins=0)

    def test_empty_input_raises(self):
        with pytest.raises(ValueError):
            reliability_bins([], [])


# ---------------------------------------------------------------------------
# ECE
# ---------------------------------------------------------------------------


class TestExpectedCalibrationError:
    def test_perfect_calibration_ece_near_zero(self):
        """When empirical rate == mean confidence in every bin, ECE ~ 0."""
        confidences, outcomes = _perfectly_calibrated_set()
        ece = expected_calibration_error(confidences, outcomes, n_bins=5)
        assert ece == pytest.approx(0.0, abs=1e-9)

    def test_overconfident_set_ece_high(self):
        """Claiming 0.95 while only 10% succeed yields a large ECE."""
        confidences, outcomes = _overconfident_set()
        ece = expected_calibration_error(confidences, outcomes, n_bins=10)
        # Single bin [0.9, 1.0]: |0.95 - 0.10| = 0.85
        assert ece == pytest.approx(0.85, abs=1e-9)
        assert ece > 0.5

    def test_ece_between_zero_and_one(self):
        confidences, outcomes = _overconfident_set()
        ece = expected_calibration_error(confidences, outcomes, n_bins=10)
        assert 0.0 <= ece <= 1.0

    def test_underconfident_set_also_high_ece(self):
        """Low confidences with mostly-successful outcomes is miscalibrated too."""
        confidences = [0.05] * 100
        outcomes = [1.0] * 90 + [0.0] * 10
        ece = expected_calibration_error(confidences, outcomes, n_bins=10)
        assert ece == pytest.approx(0.85, abs=1e-9)

    def test_ece_weighted_by_counts(self):
        """ECE is count-weighted across non-empty bins, not a plain bin mean."""
        # Bin [0.0, 0.1): 9 samples, |0.05 - 0.0| = 0.05
        # Bin [0.9, 1.0]: 1 sample,  |0.95 - 0.0| = 0.95
        # ECE = (9 * 0.05 + 1 * 0.95) / 10 = 0.14
        # (an unweighted mean over the two bins would be 0.50)
        confidences = [0.05] * 9 + [0.95]
        outcomes = [0.0] * 10
        ece = expected_calibration_error(confidences, outcomes, n_bins=10)
        assert ece == pytest.approx(0.14, abs=1e-9)

    def test_ece_increases_as_calibration_degrades(self):
        good_conf, good_out = _perfectly_calibrated_set()
        good_ece = expected_calibration_error(good_conf, good_out, n_bins=5)
        bad_conf, bad_out = _overconfident_set()
        bad_ece = expected_calibration_error(bad_conf, bad_out, n_bins=10)
        assert good_ece < bad_ece

    def test_empty_input_raises(self):
        with pytest.raises(ValueError):
            expected_calibration_error([], [])

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError, match="equal length"):
            expected_calibration_error([0.5], [1.0, 0.0])


# ---------------------------------------------------------------------------
# Platt calibration
# ---------------------------------------------------------------------------


class TestCalibratePlatt:
    def test_returns_callable_with_valid_output(self):
        """The fitted calibrator maps any confidence in [0, 1] to (0, 1)."""
        confidences = [0.1, 0.4, 0.6, 0.9] * 5
        outcomes = [0.0, 0.0, 1.0, 1.0] * 5
        calibrator = calibrate_platt(confidences, outcomes)

        assert callable(calibrator)
        for c in (0.0, 0.25, 0.5, 0.75, 1.0):
            value = calibrator(c)
            assert 0.0 < value < 1.0
            assert math.isfinite(value)

    def test_reduces_ece_on_overconfident_set(self):
        """Calibrating an overconfident set must lower its ECE."""
        confidences, outcomes = _overconfident_set()
        before = expected_calibration_error(confidences, outcomes, n_bins=10)

        calibrator = calibrate_platt(confidences, outcomes)
        calibrated = [calibrator(c) for c in confidences]
        after = expected_calibration_error(calibrated, outcomes, n_bins=10)

        assert after < before
        assert after < 0.2  # Platt should mostly fix this simple case

    def test_near_identity_on_already_calibrated_data(self):
        """On a well-calibrated set the map stays close to the identity."""
        confidences, outcomes = _perfectly_calibrated_set()
        calibrator = calibrate_platt(confidences, outcomes)
        for c in (0.1, 0.3, 0.5, 0.7, 0.9):
            assert calibrator(c) == pytest.approx(c, abs=0.15)

    def test_monotonic_mapping(self):
        """The sigmoid of an affine logit map is monotonically increasing."""
        confidences = [0.05, 0.2, 0.35, 0.5, 0.65, 0.8, 0.95] * 3
        outcomes = [0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0] * 3
        calibrator = calibrate_platt(confidences, outcomes)

        grid = [i / 20 for i in range(21)]
        values = [calibrator(c) for c in grid]
        assert all(a <= b for a, b in zip(values, values[1:]))

    def test_single_class_labels_do_not_diverge(self):
        """All-success (or all-failure) labels still yield a finite calibrator."""
        confidences = [0.9, 0.95, 0.99, 0.8]
        outcomes = [1.0, 1.0, 1.0, 1.0]
        calibrator = calibrate_platt(confidences, outcomes)
        value = calibrator(0.95)
        assert math.isfinite(value)
        assert 0.0 < value < 1.0

        calibrator_neg = calibrate_platt(confidences, [0.0, 0.0, 0.0, 0.0])
        value_neg = calibrator_neg(0.95)
        assert math.isfinite(value_neg)
        assert 0.0 < value_neg < 1.0

    def test_input_clipping(self):
        """Out-of-range inputs are clipped rather than raising."""
        confidences = [0.2, 0.4, 0.6, 0.8]
        outcomes = [0.0, 0.0, 1.0, 1.0]
        calibrator = calibrate_platt(confidences, outcomes)
        assert 0.0 < calibrator(-5.0) < 1.0
        assert 0.0 < calibrator(7.0) < 1.0

    def test_empty_input_raises(self):
        with pytest.raises(ValueError):
            calibrate_platt([], [])

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError, match="equal length"):
            calibrate_platt([0.5, 0.6], [1.0])

    def test_non_finite_input_raises(self):
        with pytest.raises(ValueError):
            calibrate_platt([float("nan")], [1.0])
