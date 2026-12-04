"""Extra quality rules over a :class:`CanonicalDocument` (Master Plan §10.2 Stage G).

These rules are *pure functions*: they never mutate the document and they do
not depend on an OCR/render engine, so they can run both inside the pipeline
and on a previously exported canonical JSON.

The emitted :class:`Warning` codes intentionally reuse the codes already
recognised by :mod:`opendoc_ai.quality.checks`, so appending the result of
:func:`run_extra_rules` before ``run_quality_checks`` lets the report escalate
to ``review_required`` automatically.

Rules:
    - :func:`detect_duplicate_text` — near-duplicate body paragraphs.
    - :func:`detect_reading_order_ambiguity` — overlapping boxes whose reading
      order is equal or adjacent (the order is not trustworthy).
    - :func:`detect_low_confidence` — elements below an engine-confidence floor.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Iterable

from opendoc_ai.schemas import BBox, CanonicalDocument, Element, ElementType, Warning

__all__ = [
    "detect_duplicate_text",
    "detect_reading_order_ambiguity",
    "detect_low_confidence",
    "run_extra_rules",
]

# Codes understood by opendoc_ai.quality.checks.review_codes.
DUPLICATE_TEXT_CODE = "DUPLICATE_TEXT_SUSPECTED"
READING_ORDER_CODE = "READING_ORDER_AMBIGUOUS"
LOW_CONFIDENCE_CODE = "OCR_LOW_CONFIDENCE"

# Body-text element types worth comparing. Headers/footers/page numbers are
# deliberately excluded: repeating them on every page is expected and would
# otherwise flood the report with false positives.
_TEXT_ELEMENT_TYPES: frozenset[ElementType] = frozenset(
    {
        ElementType.title,
        ElementType.section_heading,
        ElementType.paragraph,
        ElementType.list,
        ElementType.list_item,
        ElementType.caption,
        ElementType.footnote,
    }
)

_WHITESPACE_RE = re.compile(r"\s+", flags=re.UNICODE)
_NON_WORD_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)


def _normalize_text(text: str) -> str:
    """NFC + casefold + collapse whitespace + drop punctuation for comparison."""

    normalized = unicodedata.normalize("NFC", text)
    normalized = _NON_WORD_RE.sub(" ", normalized)
    normalized = _WHITESPACE_RE.sub(" ", normalized).strip()
    return normalized.casefold()


def _iter_text_elements(doc: CanonicalDocument) -> Iterable[tuple[int, Element]]:
    for page in doc.pages:
        for element in page.elements:
            if element.type in _TEXT_ELEMENT_TYPES:
                yield page.page_number, element


def _similarity(left: str, right: str) -> float:
    """Similarity ratio in [0, 1], with a cheap length guard."""

    if left == right:
        return 1.0
    shortest = min(len(left), len(right))
    longest = max(len(left), len(right))
    if longest == 0:
        return 0.0
    # A large length gap can never reach a high ratio; skip the expensive path.
    if shortest / longest < 0.6:
        return 0.0
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def detect_duplicate_text(
    doc: CanonicalDocument,
    *,
    min_length: int = 12,
    similarity_threshold: float = 0.9,
) -> list[Warning]:
    """Flag pairs of near-duplicate body paragraphs.

    Comparison happens on a normalization of the text (NFC, casefolded,
    punctuation removed) so OCR jitter or a changed trailing punctuation mark
    still counts as a duplicate. Text shorter than ``min_length`` characters is
    ignored to avoid flagging legitimate repeats such as "Có" or "Không".

    Args:
        doc: Canonical document to inspect (not mutated).
        min_length: Minimum normalized character length to consider.
        similarity_threshold: SequenceMatcher ratio at/above which two
            paragraphs are considered near-duplicates.

    Returns:
        A list of ``DUPLICATE_TEXT_SUSPECTED`` warnings, one per pair.
    """

    candidates: list[tuple[str, int, str]] = []  # (element id, page, normalized text)
    for page_number, element in _iter_text_elements(doc):
        normalized = _normalize_text(element.text)
        if len(normalized) < min_length:
            continue
        candidates.append((element.id, page_number, normalized))

    warnings: list[Warning] = []
    for i in range(len(candidates)):
        id_a, page_a, text_a = candidates[i]
        for j in range(i + 1, len(candidates)):
            id_b, page_b, text_b = candidates[j]
            score = _similarity(text_a, text_b)
            if score < similarity_threshold:
                continue
            same_page = page_a == page_b
            where = (
                f"trang {page_a}"
                if same_page
                else f"trang {page_a} và trang {page_b}"
            )
            warnings.append(
                Warning(
                    code=DUPLICATE_TEXT_CODE,
                    message=(
                        f"Nghi ngờ văn bản trùng lặp ({where}): "
                        f"{id_a} ~ {id_b} (độ tương đồng {score:.2f})."
                    ),
                    page_number=page_a if same_page else None,
                )
            )
    return warnings


def _bbox_iou(a: BBox, b: BBox) -> float:
    """Intersection-over-union for two boxes in the same coordinate space."""

    if a.coordinate_space is not b.coordinate_space:
        return 0.0  # boxes from different spaces are not comparable as-is
    inter_x0 = max(a.x0, b.x0)
    inter_y0 = max(a.y0, b.y0)
    inter_x1 = min(a.x1, b.x1)
    inter_y1 = min(a.y1, b.y1)
    if inter_x1 <= inter_x0 or inter_y1 <= inter_y0:
        return 0.0
    inter_area = (inter_x1 - inter_x0) * (inter_y1 - inter_y0)
    area_a = (a.x1 - a.x0) * (a.y1 - a.y0)
    area_b = (b.x1 - b.x0) * (b.y1 - b.y0)
    union = area_a + area_b - inter_area
    return inter_area / union if union > 0 else 0.0


def detect_reading_order_ambiguity(
    doc: CanonicalDocument,
    *,
    overlap_threshold: float = 0.5,
    allow_adjacent_order: bool = True,
) -> list[Warning]:
    """Flag pairs of elements whose boxes overlap and whose order is ambiguous.

    Two boxes that occupy (almost) the same region but are ordered
    consecutively, or even share the same ``reading_order`` value, cannot be
    reliably serialised. Same-``reading_order`` pairs are always flagged;
    overlapping pairs are flagged when their order values are adjacent (or
    equal). Pairs are compared only within one page and one coordinate space.

    Args:
        doc: Canonical document to inspect (not mutated).
        overlap_threshold: Minimum IoU for two boxes to count as overlapping.
        allow_adjacent_order: Also flag |order_a - order_b| == 1 (default True).

    Returns:
        A list of ``READING_ORDER_AMBIGUOUS`` warnings, one per pair.
    """

    warnings: list[Warning] = []
    for page in doc.pages:
        elements = page.elements
        for i in range(len(elements)):
            first = elements[i]
            for j in range(i + 1, len(elements)):
                second = elements[j]
                order_gap = abs(first.reading_order - second.reading_order)
                same_order = order_gap == 0
                adjacent = allow_adjacent_order and order_gap == 1
                if not (same_order or adjacent):
                    continue
                iou = _bbox_iou(first.bbox, second.bbox)
                if not same_order and iou < overlap_threshold:
                    continue
                if same_order and iou <= 0.0:
                    # Same index but disjoint boxes: still contradictory, but
                    # only report it when the regions truly collide.
                    continue
                reason = "trùng thứ tự đọc" if same_order else "thứ tự đọc liền kề"
                warnings.append(
                    Warning(
                        code=READING_ORDER_CODE,
                        message=(
                            f"Thứ tự đọc không rõ ràng ở trang {page.page_number}: "
                            f"{first.id} (order={first.reading_order}) và "
                            f"{second.id} (order={second.reading_order}) "
                            f"chồng lấn (IoU={iou:.2f}, {reason})."
                        ),
                        page_number=page.page_number,
                    )
                )
    return warnings


def detect_low_confidence(
    doc: CanonicalDocument,
    threshold: float = 0.5,
) -> list[Warning]:
    """Flag elements whose engine confidence is below ``threshold``.

    Elements with ``confidence`` unset or ``value is None`` (e.g. native PDF
    extraction, which carries no probabilistic score) are ignored.

    Args:
        doc: Canonical document to inspect (not mutated).
        threshold: Confidence floor; values strictly below it are flagged.

    Returns:
        A list of ``OCR_LOW_CONFIDENCE`` warnings, one per low-confidence
        element.
    """

    warnings: list[Warning] = []
    for page in doc.pages:
        for element in page.elements:
            confidence = element.confidence
            if confidence is None or confidence.value is None:
                continue
            if confidence.value >= threshold:
                continue
            warnings.append(
                Warning(
                    code=LOW_CONFIDENCE_CODE,
                    message=(
                        f"Độ tin cậy thấp ({confidence.value:.2f} < {threshold:.2f}) "
                        f"cho phần tử {element.id} ở trang {page.page_number}."
                    ),
                    page_number=page.page_number,
                )
            )
    return warnings


def run_extra_rules(
    doc: CanonicalDocument,
    *,
    confidence_threshold: float = 0.5,
    duplicate_similarity_threshold: float = 0.9,
    overlap_threshold: float = 0.5,
) -> list[Warning]:
    """Run every extra rule and return a de-duplicated warning list.

    This is the integration hook: call it from the quality stage and extend
    the report warnings, e.g.::

        from opendoc_ai.quality.rules import run_extra_rules

        warnings = list(doc.warnings) + run_extra_rules(doc)

    Args:
        doc: Canonical document to inspect (not mutated).
        confidence_threshold: Passed to :func:`detect_low_confidence`.
        duplicate_similarity_threshold: Passed to :func:`detect_duplicate_text`.
        overlap_threshold: Passed to :func:`detect_reading_order_ambiguity`.

    Returns:
        Warnings from all rules in a stable order, without exact duplicates.
    """

    warnings: list[Warning] = []
    warnings.extend(
        detect_duplicate_text(
            doc, similarity_threshold=duplicate_similarity_threshold
        )
    )
    warnings.extend(detect_reading_order_ambiguity(doc, overlap_threshold=overlap_threshold))
    warnings.extend(detect_low_confidence(doc, confidence_threshold))

    deduped: list[Warning] = []
    seen: set[tuple[str, str, int | None]] = set()
    for warning in warnings:
        key = (warning.code, warning.message, warning.page_number)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(warning)
    return deduped
