"""Inter-annotator agreement scoring for the OpenDoc AI dataset.

Implements Master Plan §16.4: double-annotate a portion of the data and
measure agreement between two independent annotators.

The public entry point is :func:`agreement_score`, which takes two lists of
annotation records (as produced by the annotation tooling) and returns a
single float in ``[0.0, 1.0]``:

* ``1.0`` — perfect agreement (including both lists empty).
* Known mismatches are computed, not hard-coded: missing elements, type
  disagreements, and non-overlapping bboxes all lower the score according
  to the F1/Dice formula documented below.

Matching rules:

1. Greedy one-to-one pairing of elements that share the same ``type``.
2. A pair only counts as a match when bbox IoU ≥ :data:`IOU_THRESHOLD`.
3. Score = ``2 * matches / (len(a) + len(b))`` (Dice / F1 over
   element counts). Both-empty is defined as perfect agreement.

Nothing here touches the filesystem or the network.
"""

from __future__ import annotations

from typing import Any

from opendoc_ai.schemas import ElementType

__all__ = [
    "IOU_THRESHOLD",
    "agreement_score",
    "bbox_iou",
]

#: Minimum IoU for two bboxes to be considered the same region.
IOU_THRESHOLD: float = 0.5


# ---------------------------------------------------------------------------
# Bbox helpers
# ---------------------------------------------------------------------------


def _as_bbox(record: Any) -> tuple[float, float, float, float] | None:
    """Coerce an annotation record's bbox into ``(x0, y0, x1, y1)``.

    Accepts a sequence of four numbers, a dict with ``x0``/``y0``/``x1``/``y1``,
    or an object with those attributes. Returns ``None`` when the record has
    no usable bbox (such records never match).
    """
    bbox = record.get("bbox") if isinstance(record, dict) else getattr(record, "bbox", None)
    if bbox is None:
        return None
    if isinstance(bbox, dict):
        try:
            return (
                float(bbox["x0"]),
                float(bbox["y0"]),
                float(bbox["x1"]),
                float(bbox["y1"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            x0, y0, x1, y1 = (float(v) for v in bbox)
        except (TypeError, ValueError):
            return None
        return (x0, y0, x1, y1)
    # Pydantic BBox or similar object.
    try:
        return (
            float(bbox.x0),
            float(bbox.y0),
            float(bbox.x1),
            float(bbox.y1),
        )
    except AttributeError:
        return None


def _as_type(record: Any) -> str | None:
    """Return the element type as a plain string, or ``None`` if missing."""
    raw = record.get("type") if isinstance(record, dict) else getattr(record, "type", None)
    if raw is None:
        return None
    if isinstance(raw, ElementType):
        return raw.value
    return str(raw)


def bbox_iou(
    a: tuple[float, float, float, float] | list[float],
    b: tuple[float, float, float, float] | list[float],
) -> float:
    """Axis-aligned IoU of two ``(x0, y0, x1, y1)`` boxes.

    Returns ``0.0`` when either box has zero area or they do not overlap.
    """
    ax0, ay0, ax1, ay1 = (float(v) for v in a)
    bx0, by0, bx1, by1 = (float(v) for v in b)

    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax1, bx1)
    iy1 = min(ay1, by1)

    inter_w = ix1 - ix0
    inter_h = iy1 - iy0
    if inter_w <= 0.0 or inter_h <= 0.0:
        return 0.0
    inter = inter_w * inter_h

    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    if union <= 0.0:
        return 0.0
    return inter / union


# ---------------------------------------------------------------------------
# Agreement score
# ---------------------------------------------------------------------------


def agreement_score(a: list, b: list) -> float:
    """Compute inter-annotator agreement between two annotation lists.

    Parameters
    ----------
    a, b:
        Lists of annotation records. Each record must expose ``type`` (one of
        the 18 :class:`~opendoc_ai.schemas.ElementType` values, or the
        equivalent string) and ``bbox`` (four numbers ``x0, y0, x1, y1`` in
        ``normalized_0_1`` / ``top_left``). Records missing a usable bbox or
        type never form a match.

    Returns
    -------
    float
        ``2 * matches / (len(a) + len(b))`` in ``[0.0, 1.0]``.
        Both empty lists score ``1.0`` (vacuous agreement).
        Perfect identical lists score ``1.0``.
        Known mismatches (extra/missing elements, type conflicts,
        non-overlapping boxes) produce a strictly lower, computed score.

    Notes
    -----
    Matching is greedy: for each element of ``a`` (in order), pick the
    highest-IoU unused element of ``b`` with the same ``type`` and
    IoU ≥ :data:`IOU_THRESHOLD`. Order of ``a`` is stable so scores are
    deterministic for a given pair of lists.
    """
    if not isinstance(a, list) or not isinstance(b, list):
        raise TypeError(
            f"agreement_score expects two lists, got {type(a)!r} and {type(b)!r}"
        )

    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0

    # Pre-extract typed records so missing fields are excluded up front.
    recs_a: list[tuple[str, tuple[float, float, float, float]]] = []
    for rec in a:
        t = _as_type(rec)
        box = _as_bbox(rec)
        if t is not None and box is not None:
            recs_a.append((t, box))

    recs_b: list[tuple[str, tuple[float, float, float, float]]] = []
    for rec in b:
        t = _as_type(rec)
        box = _as_bbox(rec)
        if t is not None and box is not None:
            recs_b.append((t, box))

    if not recs_a or not recs_b:
        return 0.0

    used_b: set[int] = set()
    matches = 0
    for type_a, box_a in recs_a:
        best_idx: int | None = None
        best_iou = IOU_THRESHOLD  # only accept IoU >= threshold
        for idx, (type_b, box_b) in enumerate(recs_b):
            if idx in used_b or type_a != type_b:
                continue
            iou = bbox_iou(box_a, box_b)
            if iou >= best_iou:
                best_iou = iou
                best_idx = idx
        if best_idx is not None:
            used_b.add(best_idx)
            matches += 1

    return 2.0 * matches / (len(a) + len(b))
