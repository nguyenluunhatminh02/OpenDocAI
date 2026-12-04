"""Tests for the project-level Makefile.

These tests validate the Makefile statically (parsing) and via ``make -n``
dry-runs, so they never install packages, start servers, or touch the network.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = REPO_ROOT / "Makefile"

REQUIRED_TARGETS = [
    "install",
    "test",
    "lint",
    "run-api",
    "run-worker",
    "run-web",
    "compose-up",
    "compose-down",
    "benchmark",
    "clean",
]


def _read_makefile() -> str:
    assert MAKEFILE.is_file(), f"Makefile missing at {MAKEFILE}"
    return MAKEFILE.read_text(encoding="utf-8")


def _declared_targets(text: str) -> set[str]:
    """Collect targets from ``name:`` rule lines (ignoring .PHONY and vars)."""
    targets: set[str] = set()
    for line in text.splitlines():
        if not line or line[0].isspace() or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", line)
        if match:
            targets.add(match.group(1))
    return targets


def _recipe_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("\t")]


def test_makefile_exists_and_declares_all_required_targets() -> None:
    targets = _declared_targets(_read_makefile())
    missing = [t for t in REQUIRED_TARGETS if t not in targets]
    assert not missing, f"Makefile is missing required targets: {missing}"


def test_recipes_use_tabs_never_leading_spaces() -> None:
    text = _read_makefile()
    recipes = _recipe_lines(text)
    assert recipes, "Makefile has no recipe lines"

    # Any non-blank line directly after a target rule must start with a tab.
    lines = text.splitlines()
    offenders: list[str] = []
    for idx, line in enumerate(lines):
        if not line or line[0].isspace() or line.startswith("#"):
            continue
        if line.endswith("\\"):
            continue  # variable/phony continuation, not a rule
        if not re.match(r"^[A-Za-z0-9_.-]+\s*:(?!=)", line):
            continue
        nxt = idx + 1
        while nxt < len(lines) and not lines[nxt].strip():
            nxt += 1
        if nxt < len(lines):
            candidate = lines[nxt]
            if not candidate.startswith("\t") and not re.match(
                r"^[A-Za-z0-9_.-]+\s*:(?!=)", candidate
            ):
                offenders.append(f"{idx + 1}: {candidate!r}")
    assert not offenders, "expected TAB-indented recipes, found: " + "; ".join(offenders)


def test_test_target_runs_pytest_with_venv_and_pythonpath() -> None:
    text = _read_makefile()
    # Locate the `test:` rule and capture its recipe block.
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if re.match(r"^test\s*:", ln))
    block: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("\t"):
            block.append(line)
        elif line.strip() == "":
            continue
        else:
            break
    recipe = "\n".join(block)
    assert ". .venv/bin/activate" in recipe
    assert "PYTHONPATH=python" in recipe
    assert "python -m pytest -q" in recipe


def test_phony_declares_targets() -> None:
    text = _read_makefile()
    phony_line = next((ln for ln in text.splitlines() if ln.startswith(".PHONY:")), "")
    assert phony_line, "Makefile must declare a .PHONY line"
    for target in REQUIRED_TARGETS:
        assert target in phony_line, f"{target} missing from .PHONY"


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_dry_run_renders_clean_targets() -> None:
    """``make -n`` should succeed for targets that must never fail pre-flight."""
    for target in ("test", "run-api", "run-worker", "compose-up", "compose-down"):
        result = subprocess.run(
            ["make", "-n", target],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, f"make -n {target} failed: {result.stderr}"
        assert result.stdout.strip(), f"make -n {target} produced no recipe"
