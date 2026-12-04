"""Cheap, dependency-free language detection.

This is intentionally a *heuristic* detector, not a statistical model. It is
meant for the common Vietnamese/English split in this project and it is honest
about uncertainty:

- Vietnamese is identified mainly by the *frequency of diacritic-bearing
  characters* (ă â đ ê ô ơ ư plus the six tone marks), by common Vietnamese
  stopwords, and by the proportion of Latin-script letters in the text.
- English is the fallback inside the Latin script when no Vietnamese signal is
  present.
- Anything that is empty, too short, mostly non-Latin, or sits on the fence
  between both languages is reported as ``unknown`` or with low confidence.

The public API::

    detect_language(text) -> {"code", "confidence", "signals"}
    detect_language_per_page(doc) -> [ {"page_number", "code", ...}, ... ]

``detect_language_per_page`` accepts a ``CanonicalDocument`` (uses ``.pages``),
a single ``Page``, or an iterable of ``Page``-like objects. It never mutates the
input document.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Signals / lexicons
# ---------------------------------------------------------------------------

# Vietnamese stopwords. Kept lowercase and in their *accented* form; we strip
# diacritics from both sides before matching so unaccented Vietnamese still
# contributes (with lower overall confidence, since it is genuinely ambiguous).
_VI_STOPWORDS: frozenset[str] = frozenset(
    {
        "và", "của", "là", "có", "không", "được", "trong", "một", "những",
        "các", "cho", "với", "này", "đó", "để", "khi", "người", "từ", "đã",
        "sẽ", "đang", "như", "nhưng", "hay", "thì", "mà", "ở", "ra", "vào",
        "lên", "về", "cũng", "rất", "nhiều", "ít", "tôi", "bạn", "anh",
        "chị", "em", "chúng", "họ", "cái", "con", "đi", "đến", "nếu", "vì",
        "do", "bị", "theo", "trên", "dưới", "giữa", "sau", "trước", "mỗi",
        "tất", "cả", "hoặc", "vẫn", "chỉ", "còn", "phải", "làm", "nói",
    }
)

# Common English stopwords. Note: a few overlap with Vietnamese after
# diacritic stripping (e.g. "la"/"là"), so scoring leans on diacritics too.
_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "of", "is", "are", "to", "in", "that", "for", "with",
        "this", "on", "as", "by", "at", "from", "it", "be", "was", "were",
        "or", "an", "have", "has", "had", "not", "but", "they", "we", "you",
        "i", "he", "she", "his", "her", "their", "our", "your", "which",
        "will", "would", "can", "could", "should", "there", "these", "those",
        "been", "into", "than", "then", "also", "such", "about", "more",
    }
)


def _strip_diacritics(text: str) -> str:
    """Return ``text`` with combining marks removed and đ/Đ folded to d/D."""
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return without_marks.replace("đ", "d").replace("Đ", "D")


def _has_diacritic(ch: str) -> bool:
    """True when a single character carries a diacritic (incl. đ/Đ)."""
    if ch in "đĐ":
        return True
    # A precomposed accented char decomposes into base + combining mark.
    return len(unicodedata.normalize("NFD", ch)) > 1


def _is_latin_letter(ch: str) -> bool:
    if not ch.isalpha():
        return False
    try:
        return unicodedata.name(ch).startswith("LATIN")
    except ValueError:  # unnamed code point
        return False


_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def _combine_stopwords(words: list[str], accented: frozenset[str]) -> int:
    """Count ``words`` that hit a stopword set (diacritics ignored)."""
    plain = {_strip_diacritics(w) for w in accented}
    return sum(1 for w in words if _strip_diacritics(w) in plain)


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def detect_language(text: str | None) -> dict[str, Any]:
    """Detect whether ``text`` is Vietnamese, English, or unknown.

    Returns a dict with:

    - ``code``: ``"vi"`` | ``"en"`` | ``"unknown"``
    - ``confidence``: float in ``[0, 0.99]``; capped so it never claims
      certainty. Ambiguous input yields a low value.
    - ``signals``: the raw evidence used, for debugging and audits:
      ``letter_count``, ``latin_ratio``, ``diacritic_ratio``,
      ``vi_stopword_hits``, ``en_stopword_hits``, ``vi_score``, ``en_score``,
      ``margin``.
    """
    normalized = (text or "").strip()
    words = [w.lower() for w in _TOKEN_RE.findall(normalized)]

    letters = [ch for ch in normalized if ch.isalpha()]
    letter_count = len(letters)
    latin_letters = sum(1 for ch in letters if _is_latin_letter(ch))
    latin_ratio = (latin_letters / letter_count) if letter_count else 0.0

    diacritic_letters = sum(1 for ch in letters if _has_diacritic(ch))
    diacritic_ratio = (diacritic_letters / letter_count) if letter_count else 0.0

    vi_stop = _combine_stopwords(words, _VI_STOPWORDS)
    en_stop = _combine_stopwords(words, _EN_STOPWORDS)
    total_stop = vi_stop + en_stop
    vi_frac = (vi_stop / total_stop) if total_stop else 0.5
    en_frac = (en_stop / total_stop) if total_stop else 0.5

    # Diacritic frequency saturates at ~15% of letters (comfortably above the
    # rate seen in ordinary Vietnamese prose once smoothing is applied).
    diacritic_strength = _clamp(diacritic_ratio / 0.15)

    vi_score = 0.6 * diacritic_strength + 0.4 * vi_frac
    en_score = 0.6 * (1.0 - diacritic_strength) + 0.4 * en_frac

    # --- No usable evidence ------------------------------------------------
    if letter_count == 0 or not words:
        return {
            "code": "unknown",
            "confidence": 0.0,
            "signals": {
                "letter_count": letter_count,
                "latin_ratio": round(latin_ratio, 4),
                "diacritic_ratio": round(diacritic_ratio, 4),
                "vi_stopword_hits": vi_stop,
                "en_stopword_hits": en_stop,
                "vi_score": round(vi_score, 4),
                "en_score": round(en_score, 4),
                "margin": round(abs(vi_score - en_score), 4),
            },
        }

    # Mostly non-Latin text is outside this detector's competence.
    if latin_ratio < 0.5:
        return {
            "code": "unknown",
            "confidence": _clamp(0.3 * latin_ratio),
            "signals": {
                "letter_count": letter_count,
                "latin_ratio": round(latin_ratio, 4),
                "diacritic_ratio": round(diacritic_ratio, 4),
                "vi_stopword_hits": vi_stop,
                "en_stopword_hits": en_stop,
                "vi_score": round(vi_score, 4),
                "en_score": round(en_score, 4),
                "margin": round(abs(vi_score - en_score), 4),
            },
        }

    margin = abs(vi_score - en_score)
    max_score = max(vi_score, en_score)
    # Evidence grows with text length but saturates; short snippets stay shaky.
    length_evidence = _clamp((letter_count - 4) / 60.0)

    if letter_count < 4:
        # A handful of letters ("ok", "hi") is not enough to assert a language.
        code = "unknown"
        confidence = _clamp(0.1 * letter_count)
    elif max_score < 0.35:
        code = "unknown"
        confidence = _clamp(0.2 + 0.3 * margin)
    else:
        code = "vi" if vi_score >= en_score else "en"
        # Confidence rewards a clear margin and enough text, and is capped
        # below certainty.
        confidence = _clamp(0.1 + 0.65 * margin + 0.24 * length_evidence, hi=0.99)

    return {
        "code": code,
        "confidence": round(confidence, 4),
        "signals": {
            "letter_count": letter_count,
            "latin_ratio": round(latin_ratio, 4),
            "diacritic_ratio": round(diacritic_ratio, 4),
            "vi_stopword_hits": vi_stop,
            "en_stopword_hits": en_stop,
            "vi_score": round(vi_score, 4),
            "en_score": round(en_score, 4),
            "margin": round(margin, 4),
        },
    }


def _page_text(page: Any) -> str:
    """Best-effort text extraction from a Page-like object."""
    chunks: list[str] = []
    for element in getattr(page, "elements", None) or []:
        if isinstance(element, str):
            chunk = element
        else:
            chunk = getattr(element, "text", "") or ""
        if chunk.strip():
            chunks.append(chunk)
    if not chunks:
        # Fallbacks for lighter callers: a raw ``text`` attribute or a plain str.
        fallback = getattr(page, "text", None) or (page if isinstance(page, str) else "")
        if fallback:
            chunks.append(str(fallback))
    return " ".join(chunks)


def _iter_pages(doc: Any) -> Iterable[tuple[int | None, Any]]:
    """Yield ``(page_number, page)`` from a document, page, or iterable."""
    pages = getattr(doc, "pages", None)
    if pages is not None:
        for index, page in enumerate(pages, start=1):
            yield getattr(page, "page_number", index), page
        return
    if isinstance(doc, (list, tuple)):
        for index, page in enumerate(doc, start=1):
            yield getattr(page, "page_number", None) or index, page
        return
    # A single Page (or duck-typed object with .elements).
    yield getattr(doc, "page_number", None), doc


def detect_language_per_page(doc: Any) -> list[dict[str, Any]]:
    """Run :func:`detect_language` on each page of ``doc``.

    Accepts a ``CanonicalDocument`` (with ``.pages``), a single ``Page``, or an
    iterable of ``Page``-like objects. Returns a list of dicts, each a language
    result augmented with ``page_number``. The input is never mutated.
    """
    results: list[dict[str, Any]] = []
    for page_number, page in _iter_pages(doc):
        result = detect_language(_page_text(page))
        results.append({"page_number": page_number, **result})
    return results
