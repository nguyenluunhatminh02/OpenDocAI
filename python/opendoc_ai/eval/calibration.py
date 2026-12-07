"""Confidence calibration metrics (pure functions, no I/O).

Provides the standard calibration toolbox used to judge whether a model's
reported confidences match empirical correctness rates:

* :func:`brier_score` — mean squared error between probability and outcome.
* :func:`reliability_bins` — equal-width binning of [0, 1] for reliability
  diagrams (returns per-bin mean confidence, empirical rate and count).
* :func:`expected_calibration_error` — ECE, the count-weighted mean absolute
  gap between mean confidence and empirical rate across bins.
* :func:`calibrate_platt` — Platt scaling: a pure-Python logistic fit of
  outcomes on the logit of confidence, returning a callable that maps a raw
  confidence to a calibrated probability.

All formulas are documented inline.  Nothing here touches the filesystem or
the network.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

__all__ = [
    "brier_score",
    "reliability_bins",
    "expected_calibration_error",
    "calibrate_platt",
]

# Numerical guards for logit/sigmoid.
_EPS = 1e-12
_PROB_CLIP = 1e-6

# Ridge penalty on the slope term of the Platt fit; keeps Newton's method
# finite when the data is linearly separable (or a class is missing).
_RIDGE = 1e-3


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def _validate_pairs(
    probabilities: Sequence[float],
    outcomes: Sequence[float],
    *,
    name: str,
) -> tuple[list[float], list[float]]:
    """Coerce a (values, outcomes) pair to float lists and validate them."""

    try:
        values = [float(p) for p in probabilities]
        targets = [float(y) for y in outcomes]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}: inputs must be numeric sequences") from exc

    if len(values) != len(targets):
        raise ValueError(
            f"{name}: sequences must have equal length "
            f"({len(values)} != {len(targets)})"
        )
    if not values:
        raise ValueError(f"{name}: inputs must be non-empty")

    for index, (value, target) in enumerate(zip(values, targets)):
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError(
                f"{name}: value at index {index} must be in [0, 1], got {value!r}"
            )
        if not math.isfinite(target) or not 0.0 <= target <= 1.0:
            raise ValueError(
                f"{name}: outcome at index {index} must be in [0, 1], got {target!r}"
            )

    return values, targets


def _validate_n_bins(n_bins: int) -> int:
    if not isinstance(n_bins, int) or isinstance(n_bins, bool) or n_bins < 1:
        raise ValueError(f"n_bins must be a positive integer, got {n_bins!r}")
    return n_bins


# ---------------------------------------------------------------------------
# Brier score
# ---------------------------------------------------------------------------


def brier_score(
    probabilities: Sequence[float],
    outcomes: Sequence[float],
) -> float:
    """Brier score: mean squared error between predicted probability and outcome.

    BS = (1/N) * sum_i (p_i - y_i)^2

    Lower is better; 0.0 is perfect.  Works with binary (0/1) or soft outcomes
    in [0, 1].

    Args:
        probabilities: Predicted probabilities, each in [0, 1].
        outcomes: Ground-truth outcomes, each in [0, 1].

    Returns:
        The Brier score as a float in [0, 1].

    Raises:
        ValueError: On empty inputs, length mismatch, or out-of-range values.
    """
    values, targets = _validate_pairs(probabilities, outcomes, name="brier_score")
    total = sum((p - y) ** 2 for p, y in zip(values, targets))
    return total / len(values)


# ---------------------------------------------------------------------------
# Reliability bins / ECE
# ---------------------------------------------------------------------------


def reliability_bins(
    confidences: Sequence[float],
    outcomes: Sequence[float],
    n_bins: int = 10,
) -> list[dict[str, Any]]:
    """Bin confidences into equal-width bins of [0, 1] for a reliability diagram.

    Bin ``i`` (0-based) covers ``[i / n_bins, (i + 1) / n_bins)``, left-closed
    and right-open, except the final bin which is closed on the right so that
    a confidence of exactly 1.0 is included.  With the default ``n_bins=10``
    the edges are ``0.0, 0.1, ..., 1.0``.

    Args:
        confidences: Confidence values, each in [0, 1].
        outcomes: Ground-truth outcomes aligned with ``confidences``.
        n_bins: Number of equal-width bins (must be >= 1).

    Returns:
        A list of exactly ``n_bins`` dicts in ascending bin order, each with:

        * ``bin_low`` — inclusive lower edge of the bin.
        * ``bin_high`` — exclusive upper edge (inclusive for the last bin).
        * ``mean_confidence`` — mean of the confidences falling in the bin
          (0.0 for an empty bin).
        * ``empirical_rate`` — mean of the outcomes falling in the bin
          (0.0 for an empty bin).
        * ``count`` — number of samples in the bin.

    Raises:
        ValueError: On empty inputs, length mismatch, out-of-range values,
            or an invalid ``n_bins``.
    """
    values, targets = _validate_pairs(confidences, outcomes, name="reliability_bins")
    _validate_n_bins(n_bins)

    bins: list[dict[str, float]] = []
    for i in range(n_bins):
        low = i / n_bins
        high = (i + 1) / n_bins
        in_bin: list[tuple[float, float]] = []
        for value, target in zip(values, targets):
            if i == n_bins - 1:
                belongs = low <= value <= high
            else:
                belongs = low <= value < high
            if belongs:
                in_bin.append((value, target))

        count = len(in_bin)
        if count:
            mean_confidence = sum(v for v, _ in in_bin) / count
            empirical_rate = sum(y for _, y in in_bin) / count
        else:
            mean_confidence = 0.0
            empirical_rate = 0.0

        bins.append(
            {
                "bin_low": low,
                "bin_high": high,
                "mean_confidence": mean_confidence,
                "empirical_rate": empirical_rate,
                "count": count,
            }
        )

    return bins


def expected_calibration_error(
    confidences: Sequence[float],
    outcomes: Sequence[float],
    n_bins: int = 10,
) -> float:
    """Expected Calibration Error (ECE).

    ECE = sum_b (n_b / N) * |mean_confidence_b - empirical_rate_b|

    where the sum runs over non-empty bins ``b`` of :func:`reliability_bins`.
    ECE is the count-weighted mean absolute gap between what the model claims
    and what actually happened; 0.0 is perfectly calibrated.

    Args:
        confidences: Confidence values, each in [0, 1].
        outcomes: Ground-truth outcomes aligned with ``confidences``.
        n_bins: Number of equal-width bins (must be >= 1).

    Returns:
        ECE as a float in [0, 1].

    Raises:
        ValueError: On empty inputs, length mismatch, out-of-range values,
            or an invalid ``n_bins``.
    """
    values, targets = _validate_pairs(confidences, outcomes, name="expected_calibration_error")
    _validate_n_bins(n_bins)

    bins = reliability_bins(values, targets, n_bins)
    total = len(values)
    ece = 0.0
    for entry in bins:
        count = int(entry["count"])
        if count == 0:
            continue
        gap = abs(entry["mean_confidence"] - entry["empirical_rate"])
        ece += (count / total) * gap
    return ece


# ---------------------------------------------------------------------------
# Platt scaling
# ---------------------------------------------------------------------------


def _logit(p: float) -> float:
    """logit(p) = log(p / (1 - p)), with p clipped away from 0 and 1."""
    p = min(max(p, _PROB_CLIP), 1.0 - _PROB_CLIP)
    return math.log(p / (1.0 - p))


def _sigmoid(z: float) -> float:
    """Numerically stable logistic function."""
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    exp_z = math.exp(z)
    return exp_z / (1.0 + exp_z)


def calibrate_platt(
    confidences: Sequence[float],
    outcomes: Sequence[float],
) -> Callable[[float], float]:
    """Fit Platt scaling: a logistic model of outcome on logit(confidence).

    Solves ``p = sigmoid(a * logit(c) + b)`` by damped Newton-Raphson on the
    ridge-penalised negative log-likelihood (pure Python, no sklearn):

    * inputs are the logit of each clipped confidence;
    * a small ridge on ``a`` keeps the fit finite when the data is separable
      or a class is missing;
    * when only one outcome class is present, targets are smoothed following
      Platt's rules — ``(N+ + 1) / (N+ + 2)`` for the positive class and
      ``1 / (N- + 2)`` for the negative class — so the MLE does not diverge
      and an all-failure set still maps toward 0.

    Args:
        confidences: Raw confidence values, each in [0, 1].
        outcomes: Ground-truth outcomes (0/1 or soft) in [0, 1].

    Returns:
        A callable ``calibrated(c) -> float`` mapping a raw confidence in
        [0, 1] to a calibrated probability in (0, 1).  Out-of-range inputs
        are clipped to [0, 1] before mapping.

    Raises:
        ValueError: On empty inputs, length mismatch, or out-of-range values.
    """
    values, targets = _validate_pairs(confidences, outcomes, name="calibrate_platt")

    # Platt smoothing when a class is absent (all-0 or all-1 labels).
    positives = sum(targets)
    negatives = len(targets) - positives
    if positives == 0.0 or negatives == 0.0:
        n_pos = int(round(positives))
        n_neg = len(targets) - n_pos
        # Positive class: Platt's (N+ + 1) / (N+ + 2) rule.
        pos_target = (n_pos + 1) / (n_pos + 2) if n_pos > 0 else 1.0 / 2.0
        # Negative class: Platt's ORIGINAL rule is 1 / (N- + 2) — NOT
        # (N- + 1) / (N- + 2), which would push an all-failure set toward
        # ~0.83 instead of toward 0.
        neg_target = 1.0 / (n_neg + 2) if n_neg > 0 else 1.0 / 2.0
        targets = [
            pos_target if y >= 0.5 else neg_target for y in targets
        ]

    features = [_logit(c) for c in values]
    n = len(features)

    # Newton-Raphson on w = [intercept, slope] with ridge on the slope.
    w0, w1 = 0.0, 0.0
    for _ in range(100):
        probabilities = [_sigmoid(w0 + w1 * z) for z in features]
        residuals = [p - y for p, y in zip(probabilities, targets)]

        grad0 = sum(residuals)
        grad1 = sum(r * z for r, z in zip(residuals, features)) + _RIDGE * w1

        weights = [p * (1.0 - p) for p in probabilities]
        h00 = sum(weights) + _EPS
        h01 = sum(w * z for w, z in zip(weights, features))
        h11 = sum(w * z * z for w, z in zip(weights, features)) + _RIDGE

        # Solve the 2x2 system H * delta = grad.
        det = h00 * h11 - h01 * h01
        if abs(det) < _EPS:
            break
        delta0 = (h11 * grad0 - h01 * grad1) / det
        delta1 = (h00 * grad1 - h01 * grad0) / det

        # Damped step: halve until the NLL does not increase.
        step = 1.0
        nll = _platt_nll(w0, w1, features, targets)
        for _try in range(20):
            new_w0 = w0 - step * delta0
            new_w1 = w1 - step * delta1
            new_nll = _platt_nll(new_w0, new_w1, features, targets)
            if new_nll <= nll + 1e-12:
                w0, w1 = new_w0, new_w1
                break
            step *= 0.5
        else:
            break

        if abs(delta0) < 1e-10 and abs(delta1) < 1e-10:
            break

    def calibrated(confidence: float) -> float:
        """Map a raw confidence to its calibrated probability."""
        try:
            c = float(confidence)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"confidence must be numeric, got {confidence!r}") from exc
        if not math.isfinite(c):
            raise ValueError(f"confidence must be finite, got {confidence!r}")
        c = min(max(c, 0.0), 1.0)
        # Clip away from 0/1 so extreme logits stay strictly inside (0, 1)
        # in finite-precision arithmetic.
        raw = _sigmoid(w0 + w1 * _logit(c))
        return min(max(raw, _PROB_CLIP), 1.0 - _PROB_CLIP)

    # Expose the fitted parameters for introspection / debugging.
    calibrated.intercept = w0  # type: ignore[attr-defined]
    calibrated.slope = w1  # type: ignore[attr-defined]
    return calibrated


def _platt_nll(
    w0: float,
    w1: float,
    features: Sequence[float],
    targets: Sequence[float],
) -> float:
    """Ridge-penalised negative log-likelihood of the Platt model."""
    nll = 0.0
    for z, y in zip(features, targets):
        p = _sigmoid(w0 + w1 * z)
        p = min(max(p, _EPS), 1.0 - _EPS)
        nll -= y * math.log(p) + (1.0 - y) * math.log(1.0 - p)
    nll += 0.5 * _RIDGE * w1 * w1
    return nll
