"""Field-level evaluation for Key Information Extraction (Phase 3.7).

Provides:

* :func:`normalize_value` — canonical form for comparing predicted vs gold
  field values.  Applies NFC, whitespace collapse, casefold, diacritic
  removal, currency normalisation (``1.100.000 VND`` ~ ``1100000``) and
  date normalisation (``dd/mm/yyyy`` ~ ``yyyy-mm-dd``).
* :func:`field_scores` — per-field precision / recall / F1 / exact_match /
  normalized_match plus micro and macro aggregates.

The module is pure standard library so it imports without any optional
dependency.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

__all__ = [
    "normalize_value",
    "field_scores",
]


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")


def _strip_diacritics(text: str) -> str:
    """Remove combining marks (accents / diacritics) from *text*."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


# Currency tokens that may trail (or lead) a numeric amount.
_CURRENCY_SUFFIX_RE = re.compile(
    r"\s*(?:vn(?:d|đ)|vnd|₫|đ|usd|\$|€|eur|£|gbp|¥|jpy|dong)\s*$",
    re.IGNORECASE,
)

# A value is "numeric-like" only when, after stripping optional currency
# tokens and surrounding whitespace, EVERY remaining character is a digit or
# a thousands/decimal separator.  This prevents identifiers such as
# ``HD-001`` from being mistaken for numbers.
_NUMERIC_BODY_RE = re.compile(r"^-?\d[\d.,]*$")


def _is_thousands_group(whole: str, frac: str) -> bool:
    """Decide whether ``whole + sep + frac`` is a grouped thousands amount.

    Vietnamese / European grouping writes ``1.500`` for 1500, but the very
    same shape is also a legitimate decimal (``1.085``).  A 3-digit
    fractional part is therefore treated as a thousands group ONLY when all
    of the following hold:

    * both parts are pure digits (the callers already checked the length);
    * the whole part does not start with a zero digit and is not just
      ``0`` — so ``0.085`` stays a decimal instead of collapsing to 85;
    * the fraction does not start with a zero digit — so ``1.085`` stays a
      decimal — with one carve-out: an all-zero fraction (``1.000``) is
      unambiguously written as grouped thousands and is kept as such
      (e.g. ``-1.000`` -> ``-1000``).
    """
    if not (whole.isdigit() and frac.isdigit()):
        return False
    if not whole or whole[0] == "0":
        return False  # covers whole == "0" as well
    if frac[0] == "0" and frac != "000":
        return False
    return True


def _try_parse_number(text: str) -> int | float | None:
    """Parse a *purely numeric* string, handling Vietnamese and English grouping.

    Returns ``int`` when the result is integral, ``float`` otherwise, or
    ``None`` when the string is not numeric-like (e.g. ``HD-001``).
    """
    body = text.strip()
    if not body:
        return None
    if not re.search(r"\d", body):
        return None

    # Strip trailing currency tokens (and any surrounding whitespace).
    body = _CURRENCY_SUFFIX_RE.sub("", body).strip()
    # Also allow a leading currency symbol.
    body = re.sub(r"^[\$€£¥]\s*", "", body).strip()

    if not _NUMERIC_BODY_RE.match(body):
        return None

    negative = body.startswith("-")
    if negative:
        body = body[1:]
    if not body or body in (".", ",", "-"):
        return None

    if "." in body and "," in body:
        if body.rfind(".") > body.rfind(","):
            body = body.replace(",", "")
        else:
            body = body.replace(".", "").replace(",", ".")
    elif "." in body:
        parts = body.split(".")
        if len(parts) > 2:
            body = "".join(parts)  # multiple dots => thousands separators
        else:
            whole, frac = parts
            if len(frac) == 3 and _is_thousands_group(whole, frac):
                body = whole + frac  # Vietnamese style: 1.500 => 1500
    elif "," in body:
        parts = body.split(",")
        if len(parts) > 2:
            body = "".join(parts)
        else:
            whole, frac = parts
            if len(frac) == 3 and _is_thousands_group(whole, frac):
                body = whole + frac
            else:
                body = whole + "." + frac

    try:
        number = Decimal(body)
    except InvalidOperation:
        return None

    if negative:
        number = -number
    if number == number.to_integral_value():
        return int(number)
    return float(number)


_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_SLASH_RE = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b")
_DATE_VI_RE = re.compile(
    r"ngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})",
    re.IGNORECASE,
)


def _try_parse_date(text: str) -> str | None:
    """Return ``YYYY-MM-DD`` if *text* contains a recognisable date, else ``None``."""
    lowered = _strip_diacritics(text).lower().strip()

    match = _DATE_VI_RE.search(lowered)
    if match:
        day, month, year = (int(match.group(i)) for i in (1, 2, 3))
    else:
        match = _DATE_ISO_RE.search(text)
        if match:
            year, month, day = (int(match.group(i)) for i in (1, 2, 3))
        else:
            match = _DATE_SLASH_RE.search(text)
            if match is None:
                return None
            day, month = int(match.group(1)), int(match.group(2))
            year = int(match.group(3))
            if year < 100:
                year += 2000 if year < 70 else 1900

    # Reject impossible calendar dates: ``datetime.date`` raises ValueError
    # for out-of-range fields AND for dates that do not exist (e.g.
    # 31/02/2024, 2024-02-31, 2023-02-29).
    if not (1 <= month <= 12 and 1 <= day <= 31 and 1900 <= year <= 2199):
        return None
    try:
        date(year, month, day)
    except ValueError:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def normalize_value(value: Any) -> str:
    """Return a canonical string for comparing predicted vs gold field values.

    Pipeline:

    1. Convert to string (``str(value)``).
    2. Unicode NFC normalisation.
    3. Strip leading/trailing whitespace and collapse internal runs.
    4. Casefold.
    5. If the value looks like a date, normalise to ``YYYY-MM-DD``.
    6. If the value looks like a number (optionally with currency), normalise
       to its plain numeric form (``1.100.000 VND`` -> ``1100000``).
    7. Otherwise, remove diacritics so ``"Tổng"`` and ``"Tong"`` match.
    """
    if value is None:
        return ""
    text = str(value)
    text = unicodedata.normalize("NFC", text)
    text = _WS_RE.sub(" ", text).strip()
    if not text:
        return ""
    text = text.casefold()

    # Try date first (more specific).
    date_norm = _try_parse_date(text)
    if date_norm is not None:
        return date_norm

    # Try numeric (pure amounts only; identifiers like "hd-001" fall through).
    num = _try_parse_number(text)
    if num is not None:
        return str(num)

    # Fallback: strip diacritics for accent-insensitive comparison.
    return _strip_diacritics(text).strip()


# ---------------------------------------------------------------------------
# Field-level scoring
# ---------------------------------------------------------------------------


def _per_field_score(
    pred_value: Any,
    gold_value: Any,
) -> dict[str, Any]:
    """Score a single field present in both pred and gold.

    Presence-based P/R/F1 are 1.0 (the field exists on both sides); value
    agreement is reported separately via ``exact_match`` /
    ``normalized_match``.  A value mismatch keeps presence P/R at 1.0 but
    sets ``exact_match`` to ``False``.
    """
    pred_str = "" if pred_value is None else str(pred_value).strip()
    gold_str = "" if gold_value is None else str(gold_value).strip()

    exact_match = pred_str == gold_str
    normalized_match = normalize_value(pred_value) == normalize_value(gold_value)

    return {
        "precision": 1.0,
        "recall": 1.0,
        "f1": 1.0,
        "exact_match": exact_match,
        "normalized_match": normalized_match,
        "pred_present": True,
        "gold_present": True,
        "pred_value": pred_str,
        "gold_value": gold_str,
        "pred_normalized": normalize_value(pred_value),
        "gold_normalized": normalize_value(gold_value),
    }


def field_scores(
    pred: Mapping[str, Any],
    gold: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute per-field and aggregate scores for a KIE prediction.

    ``pred`` and ``gold`` are ``{field_name: value}`` mappings.  A field
    present in ``gold`` but missing from ``pred`` counts as a false negative;
    a field present in ``pred`` but absent from ``gold`` counts as a false
    positive.  A field present in both is scored on exact and normalised
    match.

    Returns a dict with:

    * ``fields`` — per-field detail keyed by field name.
    * ``micro`` — micro-averaged ``{precision, recall, f1, exact_match_rate,
      normalized_match_rate}`` (treats every field instance equally).
    * ``macro`` — macro-averaged ``{precision, recall, f1, exact_match_rate,
      normalized_match_rate}`` (mean of per-field rates).
    """
    pred = dict(pred) if pred else {}
    gold = dict(gold) if gold else {}

    all_keys = sorted(set(pred) | set(gold))

    fields_detail: dict[str, dict[str, Any]] = {}

    # Counters for micro averaging.
    tp_exact = 0
    tp_norm = 0
    fp = 0
    fn = 0

    # Per-field P/R/F1 for macro averaging.
    per_field_precision: list[float] = []
    per_field_recall: list[float] = []
    per_field_f1: list[float] = []
    per_field_exact: list[float] = []
    per_field_norm: list[float] = []

    for key in all_keys:
        in_pred = key in pred
        in_gold = key in gold

        if in_pred and in_gold:
            detail = _per_field_score(pred[key], gold[key])
            fields_detail[key] = detail
            # This field is a "match" (present in both).
            # For P/R counting: the field is present in both, so it contributes
            # 1 TP to precision and 1 TP to recall when it matches, and
            # 0 TP + 1 FP to precision / 0 TP + 1 FN to recall when it doesn't.
            if detail["exact_match"]:
                tp_exact += 1
            if detail["normalized_match"]:
                tp_norm += 1
            # For field-presence P/R: present in both => TP for both.
            # Value mismatch is captured by exact_match_rate / normalized_match_rate.
            per_field_precision.append(1.0)
            per_field_recall.append(1.0)
            per_field_f1.append(1.0)
            per_field_exact.append(1.0 if detail["exact_match"] else 0.0)
            per_field_norm.append(1.0 if detail["normalized_match"] else 0.0)
        elif in_pred and not in_gold:
            # Extra prediction => FP.
            fields_detail[key] = {
                "precision": 0.0,
                "recall": 0.0,
                "f1": 0.0,
                "exact_match": False,
                "normalized_match": False,
                "pred_present": True,
                "gold_present": False,
                "pred_value": str(pred[key]).strip() if pred[key] is not None else "",
                "gold_value": "",
                "pred_normalized": normalize_value(pred[key]),
                "gold_normalized": "",
            }
            fp += 1
            per_field_precision.append(0.0)
            per_field_recall.append(0.0)
            per_field_f1.append(0.0)
            per_field_exact.append(0.0)
            per_field_norm.append(0.0)
        else:
            # Missing prediction => FN.
            fields_detail[key] = {
                "precision": 0.0,
                "recall": 0.0,
                "f1": 0.0,
                "exact_match": False,
                "normalized_match": False,
                "pred_present": False,
                "gold_present": True,
                "pred_value": "",
                "gold_value": str(gold[key]).strip() if gold[key] is not None else "",
                "pred_normalized": "",
                "gold_normalized": normalize_value(gold[key]),
            }
            fn += 1
            per_field_precision.append(0.0)
            per_field_recall.append(0.0)
            per_field_f1.append(0.0)
            per_field_exact.append(0.0)
            per_field_norm.append(0.0)

    # Micro: field-presence precision/recall.
    # TP for presence = fields in both pred and gold.
    tp_presence = len(all_keys) - fp - fn
    micro_precision = tp_presence / (tp_presence + fp) if (tp_presence + fp) > 0 else 0.0
    micro_recall = tp_presence / (tp_presence + fn) if (tp_presence + fn) > 0 else 0.0
    micro_f1 = (
        2 * micro_precision * micro_recall / (micro_precision + micro_recall)
        if (micro_precision + micro_recall) > 0
        else 0.0
    )
    total_fields = len(all_keys) if all_keys else 1
    micro_exact = tp_exact / total_fields
    micro_norm = tp_norm / total_fields

    # Macro: mean of per-field rates.
    n_fields = len(all_keys)
    if n_fields > 0:
        macro_precision = sum(per_field_precision) / n_fields
        macro_recall = sum(per_field_recall) / n_fields
        macro_f1 = sum(per_field_f1) / n_fields
        macro_exact = sum(per_field_exact) / n_fields
        macro_norm = sum(per_field_norm) / n_fields
    else:
        macro_precision = macro_recall = macro_f1 = 0.0
        macro_exact = macro_norm = 0.0

    return {
        "fields": fields_detail,
        "micro": {
            "precision": micro_precision,
            "recall": micro_recall,
            "f1": micro_f1,
            "exact_match_rate": micro_exact,
            "normalized_match_rate": micro_norm,
        },
        "macro": {
            "precision": macro_precision,
            "recall": macro_recall,
            "f1": macro_f1,
            "exact_match_rate": macro_exact,
            "normalized_match_rate": macro_norm,
        },
    }
