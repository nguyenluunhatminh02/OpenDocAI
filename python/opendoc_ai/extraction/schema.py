"""Declarative field specifications for rule-based Key Information Extraction.

A :class:`FieldSpec` binds a human-readable field name to a regular expression
and an optional normalizer. The regular expression MUST expose the extractable
substring either through a named group ``(?P<value>...)`` or through group 1;
when neither is present the whole match is used.

The design follows the project's "never fabricate" rule: a spec only describes
*how to locate* a value. Deciding whether a value is trustworthy (``found`` /
``uncertain`` / ``not_found``) is the job of :func:`opendoc_ai.extraction.kie.extract_fields`.

This module is pure standard library so it imports without any optional heavy
dependency (docling, paddleocr, boto3, cv2, ...).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

# A normalizer turns the raw matched text into a canonical Python value.
Normalizer = Callable[[str], Any]

__all__ = [
    "FieldSpec",
    "Normalizer",
    "DEFAULT_INVOICE_SCHEMA",
    "INVOICE_SCHEMA",
    "get_invoice_schema",
    "resolve_normalizer",
    "identity",
    "normalize_date",
    "normalize_number",
    "normalize_currency",
    "normalize_vendor",
]


# ---------------------------------------------------------------------------
# Normalizers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")


def identity(value: str) -> str:
    """Collapse runs of whitespace and trim the ends."""
    return _WS_RE.sub(" ", value).strip()


def normalize_date(value: str) -> str:
    """Normalize a date to ISO ``YYYY-MM-DD``.

    Accepts ``dd/mm/yyyy``, ``dd-mm-yyyy``, ``dd.mm.yyyy``, ISO
    ``yyyy-mm-dd`` and the Vietnamese long form
    ``ngày D tháng M năm YYYY``. Raises :class:`ValueError` for invalid or
    unrecognisable dates so the caller can mark the field ``uncertain`` instead
    of guessing.
    """
    text = value.strip().lower()

    match = re.search(
        r"ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})", text
    )
    if match:
        day, month, year = (int(match.group(i)) for i in (1, 2, 3))
    else:
        match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
        if match:
            year, month, day = (int(match.group(i)) for i in (1, 2, 3))
        else:
            match = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b", text)
            if match is None:
                raise ValueError(f"unrecognised date: {value!r}")
            day, month = int(match.group(1)), int(match.group(2))
            year = int(match.group(3))
            if year < 100:
                year += 2000 if year < 70 else 1900

    # ``date`` validates ranges (e.g. month 13) and raises ValueError.
    return date(year, month, day).isoformat()


def normalize_number(value: str) -> int | float:
    """Parse a numeric string, stripping thousands separators and currency.

    Handles Vietnamese (``1.234.567``) and English (``1,234,567.89``) grouping.
    Returns ``int`` when the result is integral, otherwise ``float``. Raises
    :class:`ValueError` when no digits are present or parsing fails.
    """
    text = value.strip()
    if not text:
        raise ValueError("empty numeric value")

    negative = text.startswith("-")
    cleaned = re.sub(r"[^\d,.\-]", "", text).replace("-", "")
    if not re.search(r"\d", cleaned):
        raise ValueError(f"no digits in {value!r}")

    if "." in cleaned and "," in cleaned:
        # The right-most separator is the decimal one.
        if cleaned.rfind(".") > cleaned.rfind(","):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "." in cleaned:
        parts = cleaned.split(".")
        if len(parts) > 2:
            cleaned = "".join(parts)  # multiple dots => thousands separators
        else:
            whole, frac = parts
            if len(frac) == 3 and whole.isdigit() and frac.isdigit():
                cleaned = whole + frac  # ``1.500`` => 1500 (Vietnamese style)
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) > 2:
            cleaned = "".join(parts)  # multiple commas => thousands separators
        else:
            whole, frac = parts
            if len(frac) == 3 and whole.isdigit() and frac.isdigit():
                cleaned = whole + frac
            else:
                cleaned = whole + "." + frac

    try:
        number = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - defensive
        raise ValueError(f"cannot parse number: {value!r}") from exc

    if negative:
        number = -number
    if number == number.to_integral_value():
        return int(number)
    return float(number)


_CURRENCY_MAP: dict[str, str] = {
    "₫": "VND",
    "đ": "VND",
    "vnd": "VND",
    "vnđ": "VND",
    "đồng": "VND",
    "$": "USD",
    "us$": "USD",
    "usd": "USD",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "¥": "JPY",
    "jpy": "JPY",
}


def normalize_currency(value: str) -> str:
    """Map a currency symbol/word to an upper-case code (``VND``, ``USD``...)."""
    key = value.strip().lower()
    if not key:
        raise ValueError("empty currency value")
    return _CURRENCY_MAP.get(key, key.upper())


_VENDOR_LABELS = (
    "nhà cung cấp",
    "đơn vị bán hàng",
    "đơn vị bán",
    "người bán hàng",
    "người bán",
    "vendor",
    "seller",
)


def normalize_vendor(value: str) -> str:
    """Clean a vendor line, dropping a leading label such as ``Nhà cung cấp:``.

    A leading Vietnamese entity type (``Công ty TNHH ...``) is intentionally
    kept because it is part of the legal name.
    """
    text = identity(value).strip(" :;,-")
    lowered = text.lower()
    for label in _VENDOR_LABELS:
        if lowered.startswith(label):
            text = text[len(label):].lstrip(" :;-")
            break
    return text.strip()


# ---------------------------------------------------------------------------
# Field specification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldSpec:
    """A single extractable field.

    Attributes
    ----------
    name:
        Stable identifier used as the key of the extraction result.
    pattern:
        Regular expression. The value is read from group ``value`` when
        present, otherwise group 1, otherwise the whole match.
    required:
        Whether downstream consumers should treat a missing value as a
        problem. ``extract_fields`` still reports ``not_found`` honestly.
    normalizer:
        Callable, registry name (``"date_iso"``, ``"number"``,
        ``"currency"``, ``"vendor_name"``, ``"identity"``) or ``None``.
    """

    name: str
    pattern: str
    required: bool = False
    normalizer: Normalizer | str | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("FieldSpec.name must be a non-empty string")
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValueError(f"invalid regex for field {self.name!r}: {exc}") from exc


_NORMALIZERS: dict[str, Normalizer] = {
    "identity": identity,
    "text": identity,
    "date": normalize_date,
    "date_iso": normalize_date,
    "number": normalize_number,
    "currency": normalize_currency,
    "vendor_name": normalize_vendor,
}


def resolve_normalizer(spec: FieldSpec) -> Normalizer:
    """Return the callable normalizer for ``spec`` (defaults to ``identity``)."""
    candidate = spec.normalizer
    if candidate is None:
        return identity
    if isinstance(candidate, str):
        try:
            return _NORMALIZERS[candidate]
        except KeyError as exc:
            raise ValueError(
                f"unknown normalizer {candidate!r} for field {spec.name!r}"
            ) from exc
    if callable(candidate):
        return candidate
    raise TypeError(
        f"normalizer for field {spec.name!r} must be callable, str or None"
    )


# ---------------------------------------------------------------------------
# Default invoice schema
# ---------------------------------------------------------------------------

_INVOICE_NUMBER_PATTERN = (
    r"(?:Số\s+(?:hóa|hoá)\s+đơn"
    r"|Mã\s+(?:số\s+)?(?:hóa|hoá)\s+đơn"
    r"|Số\s+HĐ(?:GTGT)?"
    r"|Invoice\s*(?:No\.?|Number|ID|#))"
    r"\s*[:#\-]?\s*"
    r"(?P<value>[A-Za-z0-9][A-Za-z0-9\-/_]*(?:\.[A-Za-z0-9]+)?)"
)

_INVOICE_DATE_PATTERN = (
    r"(?:Ngày\s+lập(?:\s+(?:hóa|hoá)\s+đơn)?"
    r"|Ngày\s+phát\s+hành"
    r"|Ngày\s+(?:hóa|hoá)\s+đơn"
    r"|Ngày\s+ký"
    r"|Invoice\s+Date"
    r"|Issue\s+Date"
    r"|\bDate)\s*[:\-]?\s*"
    r"(?P<value>\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}"
    r"|ngày\s+\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4})"
)

_VENDOR_PATTERN = (
    r"^[ \t]*(?P<value>(?:"
    r"Công\s+ty(?:\s+TNHH|\s+Cổ\s+phần|\s+CP|\s+MTV)?"
    r"|Nhà\s+cung\s+cấp"
    r"|Đơn\s+vị\s+bán(?:\s+hàng)?"
    r"|Người\s+bán(?:\s+hàng)?"
    r"|Vendor|Seller"
    r")[^\n]{2,140})"
)

_CURRENCY_PATTERN = r"(?P<value>VNĐ|VND|đồng|USD|EUR|JPY|GBP|₫|\bđ\b|\$|€|£)"

_SUBTOTAL_PATTERN = (
    r"(?:Tạm\s+tính"
    r"|Cộng\s+tiền\s+hàng"
    r"|Thành\s+tiền(?:\s+trước\s+thuế)?"
    r"|Tiền\s+hàng(?:\s+chưa\s+thuế)?"
    r"|Subtotal|Sub-total)"
    r"\s*[:\-]?\s*"
    r"(?P<value>-?[\d.,]+(?:\s*(?:VNĐ|VND|USD|EUR|đồng|đ|₫))?)"
)

_TAX_PATTERN = (
    r"(?:Thuế\s+GTGT(?:\s*\([^)]*\))?"
    r"|Thuế\s+VAT"
    r"|VAT(?:\s*\([^)]*\))?"
    r"|Tiền\s+thuế"
    r"|Tax(?:\s+amount)?)"
    r"\s*[:\-]?\s*"
    r"(?P<value>-?[\d.,]+\s*%?(?:\s*(?:VNĐ|VND|USD|EUR|đồng|đ|₫))?)"
)

_TOTAL_PATTERN = (
    r"\b(?:Tổng\s+cộng"
    r"|Tổng\s+thanh\s+toán"
    r"|Tổng\s+tiền(?=\s*[:\-]|\s*-?[\d.,])"
    r"|Grand\s+Total"
    r"|Total(?:\s+(?:amount|due|payment))?"
    r"|Amount\s+Due)"
    r"\s*[:\-]?\s*"
    r"(?P<value>-?[\d.,]+(?:\s*(?:VNĐ|VND|USD|EUR|đồng|đ|₫))?)"
)

DEFAULT_INVOICE_SCHEMA: tuple[FieldSpec, ...] = (
    FieldSpec("invoice_number", _INVOICE_NUMBER_PATTERN, required=True),
    FieldSpec("invoice_date", _INVOICE_DATE_PATTERN, required=True, normalizer="date_iso"),
    FieldSpec("vendor_name", _VENDOR_PATTERN, normalizer="vendor_name"),
    FieldSpec("currency", _CURRENCY_PATTERN, normalizer="currency"),
    FieldSpec("subtotal", _SUBTOTAL_PATTERN, normalizer="number"),
    FieldSpec("tax", _TAX_PATTERN, normalizer="number"),
    FieldSpec("total", _TOTAL_PATTERN, required=True, normalizer="number"),
)

INVOICE_SCHEMA: dict[str, FieldSpec] = {spec.name: spec for spec in DEFAULT_INVOICE_SCHEMA}


def get_invoice_schema() -> dict[str, FieldSpec]:
    """Return a fresh ``name -> FieldSpec`` mapping for the invoice schema."""
    return dict(INVOICE_SCHEMA)
