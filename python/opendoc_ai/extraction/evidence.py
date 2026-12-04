"""Evidence linking for extracted values.

An extracted value (a field, a key/value answer, ...) is only trustworthy when it
can be traced back to a concrete element in the canonical document. This module
builds that link: given a value string and the ``Element`` it was read from, it
locates the value inside the element's text and returns an :class:`EvidenceRef`
carrying the page number, the element id and the character span of the match.

The span is expressed in coordinates of the *original* ``element.text`` so a UI
can highlight the exact characters even when the match was performed on a
normalized copy of the text (case-folded, whitespace-collapsed, accent-folded).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from opendoc_ai.schemas.document import CanonicalDocument, Element

__all__ = [
    "EvidenceRef",
    "link_value_to_element",
    "resolve_evidence",
    "normalize_for_match",
    "find_evidence_for_value",
]


@dataclass(frozen=True)
class EvidenceRef:
    """A pointer from an extracted value to a region of the document.

    ``char_span`` is a half-open ``(start, end)`` pair of offsets into the
    *original* element text. It may be ``None`` when the value semantically
    matches the element (e.g. the whole element is the value) but no literal
    span could be resolved.
    """

    page_number: int
    element_id: str
    char_span: tuple[int, int]

    def as_dict(self) -> dict:
        return {
            "page_number": self.page_number,
            "element_id": self.element_id,
            "char_span": list(self.char_span),
        }


_WS_RE = re.compile(r"\s+")


def normalize_for_match(text: str) -> str:
    """Return a normalization used consistently for both value and element text.

    The rules are intentionally simple and deterministic:

    - Unicode NFKC normalization (folds compatibility forms).
    - Accent stripping (Vietnamese diacritics and other combining marks), so
      ``"Tổng"`` and ``"Tong"`` match.
    - Case folding.
    - Collapsing runs of whitespace to a single space and trimming.

    The same function must be applied to both sides for the span mapping in
    :func:`link_value_to_element` to be valid.
    """

    decomposed = unicodedata.normalize("NFKD", text)
    # Drop combining marks (category Mn) -> accent-insensitive matching.
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    folded = stripped.casefold()
    return _WS_RE.sub(" ", folded).strip()


def _normalized_with_index(text: str) -> tuple[str, list[int]]:
    """Normalize ``text`` while keeping a map back to original char offsets.

    Returns ``(normalized, index_map)`` where ``index_map[i]`` is the offset in
    ``text`` of the character that produced normalized char ``i``.
    """

    normalized_chars: list[str] = []
    index_map: list[int] = []
    pending_space: int | None = None

    for original_index, ch in enumerate(text):
        decomposed = unicodedata.normalize("NFKD", ch)
        stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
        folded = stripped.casefold()
        if not folded:
            continue
        if folded.isspace() or folded == " ":
            # Collapse whitespace; remember the first original offset so the
            # mapped span points back at the real whitespace character.
            if normalized_chars and pending_space is None:
                pending_space = original_index
            continue
        if pending_space is not None:
            normalized_chars.append(" ")
            index_map.append(pending_space)
            pending_space = None
        for out_ch in folded:
            normalized_chars.append(out_ch)
            index_map.append(original_index)

    return "".join(normalized_chars), index_map


def link_value_to_element(value: str, element: Element) -> EvidenceRef | None:
    """Locate ``value`` inside ``element.text`` and return an :class:`EvidenceRef`.

    Returns ``None`` when the value is empty, the element has no text, or the
    normalized value does not occur in the normalized element text.
    """

    if not value or not value.strip() or not element.text:
        return None

    haystack, index_map = _normalized_with_index(element.text)
    needle = normalize_for_match(value)
    if not needle:
        return None
    if not haystack:
        return None

    position = haystack.find(needle)
    if position < 0:
        return None

    start = index_map[position]
    last_normalized_index = position + len(needle) - 1
    end = index_map[last_normalized_index] + 1

    return EvidenceRef(
        page_number=element.provenance.page_number,
        element_id=element.id,
        char_span=(start, end),
    )


def resolve_evidence(doc: CanonicalDocument, ref: EvidenceRef) -> Element | None:
    """Resolve an :class:`EvidenceRef` back to its ``Element`` in ``doc``.

    Returns ``None`` when the referenced page or element is absent. Page numbers
    are matched on ``Page.page_number`` (1-based in the canonical schema).
    """

    for page in doc.pages:
        if page.page_number != ref.page_number:
            continue
        for element in page.elements:
            if element.id == ref.element_id:
                return element
    return None
