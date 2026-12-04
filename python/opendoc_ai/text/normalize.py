"""Text normalization helpers that preserve canonical Vietnamese text.

Design contract
---------------
* The *canonical* text is never rewritten in a lossy way. In particular,
  Vietnamese diacritics are NEVER silently stripped from canonical output.
* ``to_nfc`` only changes the Unicode composition form (NFD -> NFC); it keeps
  every diacritic intact.
* ``fold_diacritics`` produces a *derived* string intended for search only.
* ``preserve_original`` always carries both the original and the normalized
  value forward, so downstream consumers can keep the original verbatim while
  indexing a folded copy separately.

No optional heavy dependencies are required, so this module imports cleanly in
any environment.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = [
    "collapse_whitespace",
    "fold_diacritics",
    "has_diacritics",
    "normalize_for_search",
    "preserve_original",
    "to_nfc",
]

# Runs of any Unicode whitespace (spaces, tabs, newlines, NBSP, ...).
_WHITESPACE_RE = re.compile(r"\s+")

# Vietnamese letters that are single code points and therefore are not split
# into a base letter + combining mark by NFD. They must be mapped explicitly.
_SPECIAL_FOLD = str.maketrans(
    {
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
    }
)


def _require_str(value: object, name: str = "text") -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str, got {type(value).__name__}")
    return value


def to_nfc(s: str) -> str:
    """Return ``s`` in Unicode NFC form.

    This is the canonical normalization step: it makes NFD input (common from
    PDF text layers and OCR engines) composable and comparable without altering
    any diacritic.
    """

    return unicodedata.normalize("NFC", _require_str(s))


def has_diacritics(s: str) -> bool:
    """Return ``True`` when ``s`` contains combining marks or Vietnamese đ/Đ.

    Useful to assert that canonical text still carries its diacritics.
    """

    text = _require_str(s)
    if any(unicodedata.combining(ch) for ch in unicodedata.normalize("NFD", text)):
        return True
    return any(ch in "đĐ" for ch in text)


def fold_diacritics(s: str, *, preserve_case: bool = False) -> str:
    """Fold Vietnamese diacritics for search.

    The result is a *derived* field and must not replace canonical text. By
    default the result is lowercased (search keys are case-insensitive); pass
    ``preserve_case=True`` to keep the original casing.

    Example::

        >>> fold_diacritics("Tiếng Việt")
        'tieng viet'
        >>> fold_diacritics("Tiếng Việt", preserve_case=True)
        'Tieng Viet'
    """

    text = _require_str(s)
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    folded = stripped.translate(_SPECIAL_FOLD)
    folded = unicodedata.normalize("NFC", folded)
    return folded if preserve_case else folded.lower()


def collapse_whitespace(s: str) -> str:
    """Collapse every run of whitespace to a single space and strip the ends.

    Newlines, tabs and non-breaking spaces are all treated as whitespace so
    line-wrapped PDF/OCR text becomes a stable single-line value. Diacritics
    are untouched.
    """

    return _WHITESPACE_RE.sub(" ", _require_str(s)).strip()


def normalize_for_search(s: str) -> str:
    """Return a search key: NFC -> diacritic fold -> lowercase.

    This is a derived value only. It is intentionally separate from the
    canonical text so callers can index/search without losing diacritics in
    what they display or store as the document's real content.
    """

    return fold_diacritics(to_nfc(s), preserve_case=True).lower()


def _infer_method(original: str, normalized: str) -> str:
    """Best-effort description of how ``normalized`` relates to ``original``."""

    if original == normalized:
        return "none"
    if to_nfc(original) == normalized:
        return "nfc"
    if collapse_whitespace(original) == normalized:
        return "whitespace"
    if normalize_for_search(original) == normalized:
        return "search"
    if fold_diacritics(original) == normalized:
        return "fold"
    return "custom"


def preserve_original(
    original: str,
    normalized: str,
    *,
    method: str | None = None,
) -> dict[str, str]:
    """Bundle the original and normalized strings without losing either.

    Returns a dict with exactly the keys ``original``, ``normalized`` and
    ``method``. ``original`` is returned verbatim (never folded or lowercased),
    which is what lets canonical text keep its Vietnamese diacritics while a
    separate search field holds the folded form.

    ``method`` is inferred when not supplied (``none``, ``nfc``,
    ``whitespace``, ``search``, ``fold`` or ``custom``).
    """

    original_text = _require_str(original, "original")
    normalized_text = _require_str(normalized, "normalized")
    return {
        "original": original_text,
        "normalized": normalized_text,
        "method": method or _infer_method(original_text, normalized_text),
    }
