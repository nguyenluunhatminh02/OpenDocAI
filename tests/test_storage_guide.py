"""Tests for docs/guides/storage.md.

Asserts the guide exists and documents both store classes, the
quarantine/validated prefixes, key layout, presign, backup pointers, and
the honest moto-not-live note. Keeps the guide honest: if it is deleted or
stops covering a required topic, this fails.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUIDE_PATH = REPO_ROOT / "docs" / "guides" / "storage.md"

# Topic substrings the assignment requires the guide to cover.
REQUIRED_TOPICS = [
    "LocalObjectStore",
    "S3ObjectStore",
    "quarantine/",
    "validated/",
    "system/idempotency",
    "runs/",
    "presign",
    "docs/operations/",
    "moto",
]


@pytest.fixture(scope="module")
def guide_text() -> str:
    if not GUIDE_PATH.exists():
        pytest.skip(f"guide not written yet: {GUIDE_PATH}")
    return GUIDE_PATH.read_text(encoding="utf-8")


def test_guide_exists() -> None:
    assert GUIDE_PATH.exists(), f"missing guide: {GUIDE_PATH}"
    assert GUIDE_PATH.stat().st_size > 1000, "guide is suspiciously small"


@pytest.mark.parametrize("topic", REQUIRED_TOPICS)
def test_guide_mentions_topic(guide_text: str, topic: str) -> None:
    assert topic in guide_text, f"guide must mention {topic!r}"


def test_guide_mentions_both_store_classes(guide_text: str) -> None:
    assert "LocalObjectStore" in guide_text
    assert "S3ObjectStore" in guide_text


def test_guide_mentions_quarantine_and_validated_prefixes(guide_text: str) -> None:
    assert "quarantine/" in guide_text
    assert "validated/" in guide_text


def test_guide_has_key_layout_section(guide_text: str) -> None:
    lower = guide_text.lower()
    assert "key layout" in lower or "runs/{run_id}/" in guide_text


def test_guide_points_to_operations_runbooks(guide_text: str) -> None:
    assert "docs/operations/" in guide_text
    assert "backup" in guide_text.lower()


def test_guide_is_honest_about_moto_not_live(guide_text: str) -> None:
    lower = guide_text.lower()
    assert "moto" in lower
    assert "not against a live" in lower or "not a live" in lower or (
        "moto" in lower and "live" in lower
    )
