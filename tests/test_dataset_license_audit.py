"""Audit THIRD_PARTY_DATASETS.md against the datasets/ tree.

Asserts that the dataset license/provenance document exists at the repository
root and that every directory under ``datasets/`` is mentioned in it, so new
reference subsets cannot land without a provenance row (plan §16.1–16.2).
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = REPO_ROOT / "THIRD_PARTY_DATASETS.md"
DATASETS_ROOT = REPO_ROOT / "datasets"


def _dataset_dirs() -> list[Path]:
    """All directories under datasets/, including the root, sorted by path."""
    assert DATASETS_ROOT.is_dir(), f"missing datasets root: {DATASETS_ROOT}"
    dirs = [DATASETS_ROOT, *sorted(p for p in DATASETS_ROOT.rglob("*") if p.is_dir())]
    return dirs


def _relative_display(path: Path) -> str:
    """POSIX-style path relative to the repo root (e.g. ``datasets/samples``)."""
    return path.relative_to(REPO_ROOT).as_posix()


def test_third_party_datasets_doc_exists() -> None:
    assert DOC_PATH.is_file(), (
        f"missing {DOC_PATH.name} at repo root — every datasets/ directory "
        "must be listed with license/provenance"
    )


def test_doc_cites_plan_section_16_1_personal_data_policy() -> None:
    text = DOC_PATH.read_text(encoding="utf-8")
    assert "16.1" in text, "must cite plan section 16.1"
    # Policy section: no real personal data in the repository.
    lowered = text.lower()
    assert "do not commit real personal data" in lowered or (
        "do not upload real documents" in lowered
    ), "must state the plan §16.1 no-real-personal-data policy"
    assert "personal" in lowered


def test_every_datasets_directory_is_mentioned() -> None:
    text = DOC_PATH.read_text(encoding="utf-8")
    missing: list[str] = []
    for directory in _dataset_dirs():
        rel = _relative_display(directory)
        # Accept the full relative path or a table row that names the directory.
        if rel not in text and directory.name not in text:
            missing.append(rel)
    assert not missing, (
        "directories under datasets/ not mentioned in "
        f"{DOC_PATH.name}: {missing}"
    )


def test_empty_reference_dirs_marked_not_downloaded() -> None:
    """Empty reference subsets must be recorded as attempted-not-downloaded."""
    text = DOC_PATH.read_text(encoding="utf-8")
    reference_root = DATASETS_ROOT / "reference"
    if not reference_root.is_dir():
        return
    empty_children = sorted(
        p for p in reference_root.iterdir() if p.is_dir() and not any(p.iterdir())
    )
    for child in empty_children:
        rel = _relative_display(child)
        assert rel in text or child.name in text, (
            f"empty reference subset {rel} missing from {DOC_PATH.name}"
        )
        # The surrounding document must disclose the empty/unverified status.
        lowered = text.lower()
        assert "not downloaded" in lowered, (
            f"{DOC_PATH.name} must mark empty reference subsets as not downloaded"
        )
        break  # one global "not downloaded" disclosure is enough for the tree
