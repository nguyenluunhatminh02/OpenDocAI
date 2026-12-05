"""Tests for annotation guidelines coverage and agreement scoring.

Covers Master Plan §16.4:

- ``datasets/annotation-guidelines.md`` mentions every ``ElementType`` member
  (imported from ``opendoc_ai.schemas``) and the required topic sections.
- ``datasets/schemas/agreement.py::agreement_score`` unit tests: perfect
  agreement is 1.0, known mismatches are computed, empty-list edge cases.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from opendoc_ai.schemas import CoordinateSpace, ElementType, Origin

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDELINES_PATH = REPO_ROOT / "datasets" / "annotation-guidelines.md"
AGREEMENT_PATH = REPO_ROOT / "datasets" / "schemas" / "agreement.py"


def _load_agreement_module():
    spec = importlib.util.spec_from_file_location(
        "opendoc_datasets_agreement", AGREEMENT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agreement = _load_agreement_module()


# ---------------------------------------------------------------------------
# Guidelines coverage
# ---------------------------------------------------------------------------


def test_guidelines_file_exists():
    assert GUIDELINES_PATH.is_file(), (
        "datasets/annotation-guidelines.md must exist (Master Plan §16.4)"
    )


def test_guidelines_mention_every_element_type_member():
    text = GUIDELINES_PATH.read_text(encoding="utf-8")
    missing = [m.value for m in ElementType if f"`{m.value}`" not in text]
    assert not missing, f"guidelines missing ElementType members: {missing}"
    assert len(ElementType) == 18, "expected 18 ElementType members"


def test_guidelines_cover_required_topics():
    text = GUIDELINES_PATH.read_text(encoding="utf-8")
    required_topics = [
        # Coordinate convention
        "normalized_0_1",
        "top_left",
        "Coordinate Convention",
        # Uncertain labels
        "uncertain",
        "Uncertain",
        # Positive / negative examples
        "Positive Examples",
        "Negative Examples",
        # Double-annotation + thresholds + adjudication
        "Double-Annotation",
        "Adjudication",
        "threshold",
        # Versioning (plan §16.4)
        "Versioning",
        "16.4",
    ]
    for topic in required_topics:
        assert topic in text, f"annotation guidelines missing topic: {topic}"


def test_guidelines_document_all_element_types_from_schema_enum():
    """Import-based check: every live enum member appears in the guidelines."""
    text = GUIDELINES_PATH.read_text(encoding="utf-8")
    for member in ElementType:
        assert member.value in text
        assert f"`{member.value}`" in text
    # Coordinate convention tokens must match the schema enums too.
    assert CoordinateSpace.normalized_0_1.value in text
    assert Origin.top_left.value in text


# ---------------------------------------------------------------------------
# agreement_score — perfect agreement
# ---------------------------------------------------------------------------


def _ann(type_: object, bbox: object, **extra: object) -> dict:
    return {"type": type_, "bbox": bbox, **extra}


def test_agreement_score_empty_lists_is_perfect():
    assert agreement.agreement_score([], []) == 1.0


def test_agreement_score_identical_lists_is_one():
    a = [
        _ann("title", [0.0, 0.0, 1.0, 0.1]),
        _ann("paragraph", [0.0, 0.2, 1.0, 0.5]),
        _ann("footer", [0.0, 0.9, 1.0, 1.0]),
    ]
    b = [dict(item) for item in a]
    assert agreement.agreement_score(a, b) == 1.0
    assert agreement.agreement_score(b, a) == 1.0


def test_agreement_score_single_element_match():
    a = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    b = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    assert agreement.agreement_score(a, b) == 1.0


def test_agreement_score_accepts_bbox_dict_and_sequence():
    a = [_ann("title", {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 0.1})]
    b = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    assert agreement.agreement_score(a, b) == 1.0


def test_agreement_score_accepts_element_type_enum_values():
    a = [_ann(ElementType.paragraph, [0.0, 0.0, 1.0, 0.2])]
    b = [_ann("paragraph", [0.0, 0.0, 1.0, 0.2])]
    assert agreement.agreement_score(a, b) == 1.0


def test_agreement_score_symmetric_for_identical_input():
    items = [
        _ann("list", [0.1, 0.1, 0.9, 0.4]),
        _ann("list_item", [0.15, 0.12, 0.85, 0.18]),
        _ann("formula", [0.2, 0.5, 0.8, 0.6]),
    ]
    other = [dict(x) for x in items]
    assert agreement.agreement_score(items, other) == 1.0
    assert agreement.agreement_score(other, items) == 1.0


# ---------------------------------------------------------------------------
# agreement_score — known mismatches (computed, not hard-coded)
# ---------------------------------------------------------------------------


def test_agreement_score_one_empty_one_nonempty_is_zero():
    a = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    assert agreement.agreement_score(a, []) == 0.0
    assert agreement.agreement_score([], a) == 0.0


def test_agreement_score_missing_element_computed():
    """2 * 1 / (2 + 1) = 0.666..."""
    a = [
        _ann("title", [0.0, 0.0, 1.0, 0.1]),
        _ann("paragraph", [0.0, 0.2, 1.0, 0.5]),
    ]
    b = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    score = agreement.agreement_score(a, b)
    assert score == pytest.approx(2 * 1 / (2 + 1))


def test_agreement_score_type_mismatch_computed():
    """Same geometry, different type → no match → 0.0 for a single pair."""
    a = [_ann("title", [0.0, 0.0, 1.0, 0.1])]
    b = [_ann("paragraph", [0.0, 0.0, 1.0, 0.1])]
    assert agreement.agreement_score(a, b) == 0.0


def test_agreement_score_partial_type_agreement_computed():
    """One shared type match, one type conflict: 2*1/(2+2) = 0.5."""
    a = [
        _ann("title", [0.0, 0.0, 1.0, 0.1]),
        _ann("paragraph", [0.0, 0.2, 1.0, 0.5]),
    ]
    b = [
        _ann("title", [0.0, 0.0, 1.0, 0.1]),
        _ann("footer", [0.0, 0.2, 1.0, 0.5]),
    ]
    assert agreement.agreement_score(a, b) == pytest.approx(0.5)


def test_agreement_score_non_overlapping_same_type_is_zero():
    a = [_ann("paragraph", [0.0, 0.0, 0.4, 0.1])]
    b = [_ann("paragraph", [0.6, 0.0, 1.0, 0.1])]
    assert agreement.agreement_score(a, b) == 0.0


def test_agreement_score_partial_overlap_below_threshold_is_zero():
    """IoU below 0.5 → no match even though types agree."""
    a = [_ann("paragraph", [0.0, 0.0, 1.0, 0.1])]
    b = [_ann("paragraph", [0.0, 0.0, 0.4, 0.1])]  # IoU = 0.4 < 0.5
    assert agreement.bbox_iou(a[0]["bbox"], b[0]["bbox"]) == pytest.approx(0.4)
    assert agreement.agreement_score(a, b) == 0.0


def test_agreement_score_greedy_matching_prefers_best_iou():
    """Two same-type candidates: the higher-IoU partner is chosen."""
    a = [_ann("paragraph", [0.0, 0.0, 1.0, 0.2])]
    b = [
        _ann("paragraph", [0.0, 0.0, 0.55, 0.2]),  # IoU ≈ 0.55
        _ann("paragraph", [0.0, 0.0, 1.0, 0.2]),  # IoU = 1.0
    ]
    score = agreement.agreement_score(a, b)
    # One match out of 1+2 → 2*1/3
    assert score == pytest.approx(2 * 1 / 3)
    # The perfect partner was selectable; with only it present, score is 1.0.
    assert agreement.agreement_score(a, [b[1]]) == 1.0


def test_agreement_score_records_without_bbox_do_not_match():
    a = [
        {"type": "title"},
        {"type": "paragraph", "bbox": [0.0, 0.0, 1.0, 0.1]},
    ]
    b = [
        {"type": "title"},
        {"type": "paragraph", "bbox": [0.0, 0.0, 1.0, 0.1]},
    ]
    # Only the paragraph has a bbox → one match among 2+2 records.
    assert agreement.agreement_score(a, b) == pytest.approx(2 * 1 / 4)


def test_agreement_score_rejects_non_list_arguments():
    with pytest.raises(TypeError):
        agreement.agreement_score(None, [])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        agreement.agreement_score([], "not-a-list")  # type: ignore[arg-type]


def test_agreement_score_result_always_in_unit_interval():
    cases = [
        ([], []),
        ([_ann("title", [0.0, 0.0, 1.0, 0.1])], []),
        ([_ann("title", [0.0, 0.0, 1.0, 0.1])], [_ann("title", [0.0, 0.0, 1.0, 0.1])]),
        (
            [_ann("title", [0.0, 0.0, 1.0, 0.1]), _ann("paragraph", [0.0, 0.2, 1.0, 0.5])],
            [_ann("footer", [0.0, 0.9, 1.0, 1.0])],
        ),
    ]
    for a, b in cases:
        score = agreement.agreement_score(a, b)
        assert 0.0 <= score <= 1.0


def test_iou_helper_known_values():
    assert agreement.bbox_iou([0.0, 0.0, 1.0, 1.0], [0.0, 0.0, 1.0, 1.0]) == pytest.approx(1.0)
    assert agreement.bbox_iou([0.0, 0.0, 1.0, 1.0], [2.0, 2.0, 3.0, 3.0]) == 0.0
    # Half overlap horizontally (same height): inter = 0.5, union = 1.5 → 1/3
    assert agreement.bbox_iou([0.0, 0.0, 1.0, 1.0], [0.5, 0.0, 1.5, 1.0]) == pytest.approx(
        0.5 / 1.5
    )
    # Partial overlap on both axes: inter = 0.25, union = 1.25 → 0.2
    assert agreement.bbox_iou([0.0, 0.0, 1.0, 1.0], [0.5, 0.0, 1.5, 0.5]) == pytest.approx(
        0.25 / 1.25
    )
