"""Tests for evaluation metrics module."""

from __future__ import annotations

import pytest

from opendoc_ai.eval.metrics import (
    bbox_iou,
    char_error_rate,
    precision_recall_f1,
    table_cell_f1,
    word_error_rate,
)


class TestCharErrorRate:
    """Tests for character error rate."""

    def test_identical_strings_cer_zero(self):
        """Identical strings should have CER = 0."""
        ref = "Hello, world!"
        hyp = "Hello, world!"
        assert char_error_rate(ref, hyp) == 0.0

    def test_one_char_wrong_cer_positive_and_less_than_one(self):
        """One character wrong should give CER > 0 and < 1."""
        ref = "Hello"
        hyp = "Hallo"  # 'e' -> 'a'
        cer = char_error_rate(ref, hyp)
        assert cer > 0.0
        assert cer < 1.0
        assert cer == pytest.approx(1 / 5)  # 1 substitution out of 5 chars

    def test_empty_strings(self):
        """Both empty strings should have CER = 0."""
        assert char_error_rate("", "") == 0.0

    def test_empty_reference_nonempty_hypothesis(self):
        """Empty reference with non-empty hypothesis should return inf."""
        assert char_error_rate("", "hello") == float('inf')

    def test_completely_different(self):
        """Completely different strings should have CER = 1 (for same length)."""
        ref = "abc"
        hyp = "xyz"
        cer = char_error_rate(ref, hyp)
        assert cer == pytest.approx(1.0)

    def test_insertion(self):
        """Insertion should increase CER."""
        ref = "abc"
        hyp = "abxc"
        cer = char_error_rate(ref, hyp)
        assert cer == pytest.approx(1 / 3)

    def test_deletion(self):
        """Deletion should increase CER."""
        ref = "abcd"
        hyp = "abd"
        cer = char_error_rate(ref, hyp)
        assert cer == pytest.approx(1 / 4)


class TestWordErrorRate:
    """Tests for word error rate."""

    def test_identical_strings_wer_zero(self):
        """Identical strings should have WER = 0."""
        ref = "the quick brown fox"
        hyp = "the quick brown fox"
        assert word_error_rate(ref, hyp) == 0.0

    def test_one_word_wrong(self):
        """One word wrong should give WER > 0."""
        ref = "the quick brown fox"
        hyp = "the slow brown fox"
        wer = word_error_rate(ref, hyp)
        assert wer > 0.0
        assert wer == pytest.approx(1 / 4)

    def test_empty_strings(self):
        """Both empty strings should have WER = 0."""
        assert word_error_rate("", "") == 0.0

    def test_completely_different(self):
        """Completely different word sequences should have WER = 1."""
        ref = "one two three"
        hyp = "four five six"
        wer = word_error_rate(ref, hyp)
        assert wer == pytest.approx(1.0)


class TestPrecisionRecallF1:
    """Tests for precision, recall, and F1."""

    def test_perfect_match_f1_one(self):
        """Perfect match should have F1 = 1."""
        pred = ["field1", "field2", "field3"]
        gold = ["field1", "field2", "field3"]
        result = precision_recall_f1(pred, gold)
        assert result['precision'] == 1.0
        assert result['recall'] == 1.0
        assert result['f1'] == 1.0

    def test_no_overlap(self):
        """No overlap should have precision = recall = f1 = 0."""
        pred = ["field1", "field2"]
        gold = ["field3", "field4"]
        result = precision_recall_f1(pred, gold)
        assert result['precision'] == 0.0
        assert result['recall'] == 0.0
        assert result['f1'] == 0.0

    def test_partial_overlap(self):
        """Partial overlap should give intermediate values."""
        pred = ["field1", "field2", "field3"]
        gold = ["field2", "field3", "field4"]
        result = precision_recall_f1(pred, gold)
        # TP=2, FP=1, FN=1
        assert result['precision'] == pytest.approx(2 / 3)
        assert result['recall'] == pytest.approx(2 / 3)
        assert result['f1'] == pytest.approx(2 / 3)

    def test_empty_both(self):
        """Both empty should return all zeros."""
        result = precision_recall_f1([], [])
        assert result['precision'] == 0.0
        assert result['recall'] == 0.0
        assert result['f1'] == 0.0


class TestBboxIou:
    """Tests for bounding box IoU."""

    def test_identical_boxes_iou_one(self):
        """Identical boxes should have IoU = 1."""
        box = (0.0, 0.0, 1.0, 1.0)
        assert bbox_iou(box, box) == 1.0

    def test_no_overlap(self):
        """Non-overlapping boxes should have IoU = 0."""
        box_a = (0.0, 0.0, 1.0, 1.0)
        box_b = (2.0, 2.0, 3.0, 3.0)
        assert bbox_iou(box_a, box_b) == 0.0

    def test_partial_overlap(self):
        """Partially overlapping boxes should have 0 < IoU < 1."""
        box_a = (0.0, 0.0, 2.0, 2.0)
        box_b = (1.0, 1.0, 3.0, 3.0)
        iou = bbox_iou(box_a, box_b)
        # Intersection: (1,1) to (2,2) = 1x1 = 1
        # Union: 4 + 4 - 1 = 7
        assert iou == pytest.approx(1 / 7)

    def test_contained_box(self):
        """One box contained in another should have IoU = smaller_area / larger_area."""
        box_a = (0.0, 0.0, 4.0, 4.0)  # area = 16
        box_b = (1.0, 1.0, 2.0, 2.0)  # area = 1
        iou = bbox_iou(box_a, box_b)
        # Intersection = 1, Union = 16 + 1 - 1 = 16
        assert iou == pytest.approx(1 / 16)

    def test_zero_area_box(self):
        """Zero-area box should have IoU = 0."""
        box_a = (1.0, 1.0, 1.0, 1.0)  # zero area
        box_b = (0.0, 0.0, 2.0, 2.0)
        assert bbox_iou(box_a, box_b) == 0.0


class TestTableCellF1:
    """Tests for table cell F1."""

    def test_perfect_match_f1_one(self):
        """Perfect match should have F1 = 1."""
        pred = [
            {'row': 0, 'column': 0, 'text': 'A'},
            {'row': 0, 'column': 1, 'text': 'B'},
            {'row': 1, 'column': 0, 'text': 'C'},
        ]
        gold = [
            {'row': 0, 'column': 0, 'text': 'A'},
            {'row': 0, 'column': 1, 'text': 'B'},
            {'row': 1, 'column': 0, 'text': 'C'},
        ]
        assert table_cell_f1(pred, gold) == 1.0

    def test_no_overlap(self):
        """No overlap should have F1 = 0."""
        pred = [
            {'row': 0, 'column': 0, 'text': 'A'},
            {'row': 0, 'column': 1, 'text': 'B'},
        ]
        gold = [
            {'row': 1, 'column': 0, 'text': 'C'},
            {'row': 1, 'column': 1, 'text': 'D'},
        ]
        assert table_cell_f1(pred, gold) == 0.0

    def test_partial_overlap(self):
        """Partial overlap should give intermediate F1."""
        pred = [
            {'row': 0, 'column': 0, 'text': 'A'},
            {'row': 0, 'column': 1, 'text': 'B'},
            {'row': 1, 'column': 0, 'text': 'C'},
        ]
        gold = [
            {'row': 0, 'column': 0, 'text': 'A'},
            {'row': 0, 'column': 1, 'text': 'B'},
            {'row': 1, 'column': 1, 'text': 'D'},
        ]
        # Matched: (0,0), (0,1) = 2
        # Precision: 2/3, Recall: 2/3, F1: 2/3
        assert table_cell_f1(pred, gold) == pytest.approx(2 / 3)

    def test_empty_both(self):
        """Both empty should return F1 = 0."""
        assert table_cell_f1([], []) == 0.0

    def test_text_ignored(self):
        """Text content should be ignored; only position matters."""
        pred = [
            {'row': 0, 'column': 0, 'text': 'Different'},
        ]
        gold = [
            {'row': 0, 'column': 0, 'text': 'Text'},
        ]
        assert table_cell_f1(pred, gold) == 1.0
