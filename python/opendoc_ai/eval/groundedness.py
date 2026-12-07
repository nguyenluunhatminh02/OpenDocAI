"""Groundedness checks for extracted field values (Phase 3.7).

A field value is *grounded* when it can be found (as a normalised substring)
inside at least one of the supplied evidence texts.  The
:func:`hallucination_rate` reports the fraction of fields that are NOT
grounded.

:func:`evaluate_kie_run` combines field-level scoring
(:func:`opendoc_ai.eval.fields.field_scores`) with groundedness into a
single report dict.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable, Mapping, Sequence

from opendoc_ai.eval.fields import (
    _try_parse_date,
    _try_parse_number,
    field_scores,
    normalize_value,
)

__all__ = [
    "grounded",
    "hallucination_rate",
    "evaluate_kie_run",
]

_WS_RE = re.compile(r"\s+")

# Number-like tokens used for numeric-equivalence checks inside evidence.
_NUM_TOKEN_RE = re.compile(r"-?\d+(?:[.,]\d{3})*(?:[.,]\d+)?")

# Date-like tokens used for date-equivalence checks inside evidence.
_DATE_TOKEN_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}"
    r"|ngày\s+\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4})\b",
    re.IGNORECASE,
)


def _strip_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _light_norm(text: str) -> str:
    """NFC + casefold + diacritic strip + whitespace collapse (no number rewrite)."""
    text = unicodedata.normalize("NFC", str(text))
    text = _WS_RE.sub(" ", text).strip().casefold()
    return _strip_diacritics(text).strip()


def _grounded_normalized(field_value: Any, evidence_norms: Sequence[str]) -> bool:
    """Check *field_value* against pre-normalised evidence strings.

    Matching strategy (in order):

    1. Substring of the light-normalised needle in the light-normalised
       haystack — handles diacritics, case and whitespace.
    2. Numeric equivalence — if the field parses as a number, any equal
       amount token in the evidence counts (``1100000`` ~ ``1.100.000``).
    3. Date equivalence — if the field parses as a date, any equal date
       token in the evidence counts (``2026-03-15`` ~ ``15/03/2026``).
    """
    if field_value is None:
        return True
    value_str = str(field_value).strip()
    if not value_str:
        return True

    light_needle = _light_norm(value_str)
    if not light_needle:
        return True

    num = _try_parse_number(value_str)
    iso = _try_parse_date(value_str)

    for haystack in evidence_norms:
        # 1. Plain normalized substring (covers identifiers, names, ...).
        if light_needle in haystack:
            return True

        # 2. Numeric equivalence.
        if num is not None:
            for token in _NUM_TOKEN_RE.findall(haystack):
                other = _try_parse_number(token)
                if other is not None and other == num:
                    return True

        # 3. Date equivalence.
        if iso is not None:
            for token in _DATE_TOKEN_RE.findall(haystack):
                if _try_parse_date(token) == iso:
                    return True
            if iso in haystack:
                return True

    return False


def grounded(
    field_value: Any,
    evidence_texts: Sequence[str] | Iterable[str],
) -> bool:
    """Return ``True`` when *field_value* appears in at least one evidence text.

    Matching is diacritic-, case- and whitespace-insensitive.  Amounts and
    dates are also compared in normalised form, so ``1.100.000 VND`` counts
    as grounded against evidence containing ``1100000``, and ``15/03/2026``
    against ``2026-03-15``.

    An empty / ``None`` field value is considered grounded (there is nothing
    to hallucinate).  An empty evidence list with a non-empty value returns
    ``False``.
    """
    evidence_norms = [_light_norm(str(e)) for e in evidence_texts if e]
    return _grounded_normalized(field_value, evidence_norms)


def hallucination_rate(
    fields: Mapping[str, Any],
    evidence_texts: Sequence[str] | Iterable[str],
) -> float:
    """Fraction of non-empty *fields* that are NOT grounded in *evidence_texts*.

    Returns ``0.0`` when there are no non-empty fields (nothing to
    hallucinate).  The evidence list is materialised once so it can be
    reused across fields.
    """
    evidence_list = list(evidence_texts)
    total = 0
    ungrounded = 0
    for _name, value in fields.items():
        if value is None:
            continue
        value_str = str(value).strip()
        if not value_str:
            continue
        total += 1
        if not grounded(value, evidence_list):
            ungrounded += 1
    if total == 0:
        return 0.0
    return ungrounded / total


def evaluate_kie_run(
    pred_fields: Mapping[str, Any],
    gold_fields: Mapping[str, Any],
    evidence_texts: Sequence[str] | Iterable[str],
) -> dict[str, Any]:
    """Full evaluation report for one KIE run.

    Combines :func:`field_scores` with per-field groundedness checks and an
    overall hallucination rate.

    Returns a dict with:

    * ``field_scores`` — the output of
      :func:`opendoc_ai.eval.fields.field_scores`.
    * ``groundedness`` — per-field ``{field_name: bool}``.
    * ``hallucination_rate`` — float in ``[0, 1]``.
    * ``summary`` — convenience dict with ``micro_f1``, ``normalized_match_rate``,
      ``hallucination_rate`` and ``field_count``.
    """
    scores = field_scores(pred_fields, gold_fields)
    evidence_list = list(evidence_texts)

    # Pre-normalise evidence once for substring checks.
    evidence_norms = [_light_norm(str(e)) for e in evidence_list if e]

    groundedness: dict[str, bool] = {}
    for name, value in pred_fields.items():
        groundedness[name] = _grounded_normalized(value, evidence_norms)

    # Hallucination rate over predicted fields only.
    h_rate = hallucination_rate(pred_fields, evidence_list)

    summary = {
        "micro_f1": scores["micro"]["f1"],
        "normalized_match_rate": scores["micro"]["normalized_match_rate"],
        "hallucination_rate": h_rate,
        "field_count": len(scores["fields"]),
    }

    return {
        "field_scores": scores,
        "groundedness": groundedness,
        "hallucination_rate": h_rate,
        "summary": summary,
    }
