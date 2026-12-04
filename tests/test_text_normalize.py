"""Tests for opendoc_ai.text.normalize.

Focus: canonical text must keep Vietnamese diacritics; folding is a separate,
derived search field; the original is always preserved.
"""

from __future__ import annotations

import unicodedata

import pytest

from opendoc_ai.text.normalize import (
    collapse_whitespace,
    fold_diacritics,
    has_diacritics,
    normalize_for_search,
    preserve_original,
    to_nfc,
)

CANONICAL = "Tiếng Việt"


def test_nfd_input_is_normalized_to_nfc() -> None:
    nfd = unicodedata.normalize("NFD", CANONICAL)
    assert nfd != CANONICAL, "NFD form should differ from the precomposed form"

    result = to_nfc(nfd)

    assert result == CANONICAL
    assert unicodedata.is_normalized("NFC", result)
    # Diacritics survive the canonical normalization step.
    assert has_diacritics(result)


def test_fold_diacritics_produces_search_form() -> None:
    assert fold_diacritics(CANONICAL) == "tieng viet"
    assert fold_diacritics("Đường phố Hà Nội") == "duong pho ha noi"


def test_fold_can_preserve_case() -> None:
    assert fold_diacritics(CANONICAL, preserve_case=True) == "Tieng Viet"


def test_collapse_whitespace_handles_wrapped_text() -> None:
    raw = "  Xin\tchào\n\nViệt   Nam  "
    assert collapse_whitespace(raw) == "Xin chào Việt Nam"
    assert collapse_whitespace("") == ""


def test_normalize_for_search_is_derived_not_canonical() -> None:
    original = CANONICAL
    search_key = normalize_for_search(original)

    assert search_key == "tieng viet"
    # The canonical/original string is untouched by producing a search key.
    assert original == CANONICAL
    assert has_diacritics(original)


def test_preserve_original_keeps_both_forms() -> None:
    original = unicodedata.normalize("NFD", CANONICAL)
    normalized = to_nfc(original)

    payload = preserve_original(original, normalized)

    assert set(payload) == {"original", "normalized", "method"}
    assert payload["original"] == original  # verbatim, still NFD
    assert payload["normalized"] == CANONICAL  # diacritics intact
    assert payload["method"] == "nfc"
    assert has_diacritics(payload["normalized"])


def test_preserve_original_reports_no_change() -> None:
    payload = preserve_original("abc", "abc")
    assert payload["method"] == "none"


def test_non_string_inputs_are_rejected() -> None:
    with pytest.raises(TypeError):
        to_nfc(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        fold_diacritics(123)  # type: ignore[arg-type]
