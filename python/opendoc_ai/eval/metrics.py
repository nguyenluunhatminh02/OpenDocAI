"""Evaluation metrics for document intelligence (Master Plan §18).

Provides character-level and word-level error rates (CER/WER), field extraction
precision/recall/F1, bounding box IoU, and table cell F1. All formulas are
documented inline.
"""

from __future__ import annotations

from typing import Sequence


def _levenshtein_distance(s1: str, s2: str) -> int:
    """Compute Levenshtein edit distance between two strings.

    Uses dynamic programming with O(min(len(s1), len(s2))) space.
    """
    if len(s1) < len(s2):
        return _levenshtein_distance(s2, s1)

    if len(s2) == 0:
        return len(s1)

    previous_row = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    return previous_row[-1]


def char_error_rate(ref: str, hyp: str) -> float:
    """Character Error Rate (CER).

    CER = (S + D + I) / N
    where S = substitutions, D = deletions, I = insertions, N = len(ref).

    Equivalent to Levenshtein distance / len(ref).

    Args:
        ref: Reference (ground truth) string.
        hyp: Hypothesis (predicted) string.

    Returns:
        CER as a float >= 0. Returns 0.0 if ref is empty and hyp is empty.
        Returns float('inf') if ref is empty but hyp is not.
    """
    if not ref:
        return 0.0 if not hyp else float('inf')

    distance = _levenshtein_distance(ref, hyp)
    return distance / len(ref)


def word_error_rate(ref: str, hyp: str) -> float:
    """Word Error Rate (WER).

    WER = (S + D + I) / N
    where S = word substitutions, D = word deletions, I = word insertions,
    N = number of words in ref.

    Args:
        ref: Reference (ground truth) string.
        hyp: Hypothesis (predicted) string.

    Returns:
        WER as a float >= 0. Returns 0.0 if ref is empty and hyp is empty.
        Returns float('inf') if ref is empty but hyp is not.
    """
    ref_words = ref.split()
    hyp_words = hyp.split()

    if not ref_words:
        return 0.0 if not hyp_words else float('inf')

    # Use Levenshtein on word sequences
    distance = _levenshtein_distance_words(ref_words, hyp_words)
    return distance / len(ref_words)


def _levenshtein_distance_words(words1: Sequence[str], words2: Sequence[str]) -> int:
    """Compute Levenshtein distance between two word sequences."""
    if len(words1) < len(words2):
        return _levenshtein_distance_words(words2, words1)

    if len(words2) == 0:
        return len(words1)

    previous_row = list(range(len(words2) + 1))
    for i, w1 in enumerate(words1):
        current_row = [i + 1]
        for j, w2 in enumerate(words2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (w1 != w2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    return previous_row[-1]


def precision_recall_f1(
    pred_fields: Sequence[str],
    gold_fields: Sequence[str],
) -> dict[str, float]:
    """Compute precision, recall, and F1 for field extraction.

    Treats each field as a discrete item. A field is correct if it appears
    in both pred and gold (exact string match).

    Precision = TP / (TP + FP)
    Recall = TP / (TP + FN)
    F1 = 2 * (Precision * Recall) / (Precision + Recall)

    Args:
        pred_fields: Predicted field values.
        gold_fields: Ground truth field values.

    Returns:
        Dict with keys 'precision', 'recall', 'f1', each a float in [0, 1].
        Returns {'precision': 0.0, 'recall': 0.0, 'f1': 0.0} if both are empty.
    """
    pred_set = set(pred_fields)
    gold_set = set(gold_fields)

    tp = len(pred_set & gold_set)
    fp = len(pred_set - gold_set)
    fn = len(gold_set - pred_set)

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    return {
        'precision': precision,
        'recall': recall,
        'f1': f1,
    }


def bbox_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    """Intersection over Union (IoU) for two bounding boxes.

    Each box is (x0, y0, x1, y1) with x1 >= x0 and y1 >= y0.

    IoU = intersection_area / union_area

    Args:
        a: First bounding box as (x0, y0, x1, y1).
        b: Second bounding box as (x0, y0, x1, y1).

    Returns:
        IoU as a float in [0, 1]. Returns 0.0 if either box has zero area
        or if they do not intersect.
    """
    x0_a, y0_a, x1_a, y1_a = a
    x0_b, y0_b, x1_b, y1_b = b

    # Compute intersection
    x0_inter = max(x0_a, x0_b)
    y0_inter = max(y0_a, y0_b)
    x1_inter = min(x1_a, x1_b)
    y1_inter = min(y1_a, y1_b)

    if x1_inter < x0_inter or y1_inter < y0_inter:
        return 0.0

    intersection_area = (x1_inter - x0_inter) * (y1_inter - y0_inter)

    # Compute union
    area_a = (x1_a - x0_a) * (y1_a - y0_a)
    area_b = (x1_b - x0_b) * (y1_b - y0_b)
    union_area = area_a + area_b - intersection_area

    if union_area <= 0:
        return 0.0

    return intersection_area / union_area


def table_cell_f1(
    pred_cells: Sequence[dict],
    gold_cells: Sequence[dict],
) -> float:
    """F1 score for table cell extraction.

    Each cell is a dict with at least 'row' and 'column' keys. A predicted
    cell matches a gold cell if they have the same (row, column) position.

    Computes F1 = 2 * (Precision * Recall) / (Precision + Recall) where:
    - Precision = matched_cells / pred_cells
    - Recall = matched_cells / gold_cells

    Args:
        pred_cells: Sequence of predicted cell dicts, each with 'row' and 'column'.
        gold_cells: Sequence of gold cell dicts, each with 'row' and 'column'.

    Returns:
        F1 score as a float in [0, 1]. Returns 0.0 if both are empty.
    """
    pred_positions = {(cell['row'], cell['column']) for cell in pred_cells}
    gold_positions = {(cell['row'], cell['column']) for cell in gold_cells}

    matched = len(pred_positions & gold_positions)
    precision = matched / len(pred_positions) if pred_positions else 0.0
    recall = matched / len(gold_positions) if gold_positions else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    return f1
