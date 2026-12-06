"""Regression tests for the P1-deps claim.

The fix agent verified that ``pydantic-settings`` and ``sqlalchemy`` are
declared in ``pyproject.toml`` and updated a stale Dockerfile comment that
still claimed they were absent from the project metadata.

These tests fail if that fix is reverted:

* the old comment wording reappears in ``Dockerfile.worker``
* the comment claims the deps are *not* declared in ``pyproject.toml``
* either dependency disappears from ``pyproject.toml``
* either package name disappears from the worker install line
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "infra" / "docker" / "Dockerfile.worker"
PYPROJECT = REPO_ROOT / "pyproject.toml"

STALE_PHRASES = (
    "not yet in pyproject.toml",
    "not yet declared in pyproject",
    "absent from pyproject",
)


def _dockerfile_text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _pyproject_text() -> str:
    return PYPROJECT.read_text(encoding="utf-8")


def _pip_install_lines() -> list[str]:
    """Return non-comment pip install instruction lines from the Dockerfile."""
    lines: list[str] = []
    buffer = ""
    for raw in _dockerfile_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        if "pip install" in buffer:
            lines.append(buffer.strip())
        buffer = ""
    if buffer.strip() and "pip install" in buffer:
        lines.append(buffer.strip())
    return lines


def _declared_dependencies() -> set[str]:
    """Extract distribution names from the ``[project] dependencies`` array."""
    text = _pyproject_text()
    match = re.search(
        r"dependencies\s*=\s*\[(.*?)\]",
        text,
        flags=re.DOTALL,
    )
    assert match, "pyproject.toml must declare [project] dependencies = [...]"
    body = match.group(1)
    deps: set[str] = set()
    for entry in re.findall(r'"([^"]+)"', body):
        name = re.split(r"[><=!\[ ;]", entry, maxsplit=1)[0].strip().lower()
        if name:
            deps.add(name)
    return deps


def test_dockerfile_comment_does_not_use_stale_wording() -> None:
    """The pre-fix comment claimed deps were missing from pyproject.toml."""
    text = _dockerfile_text().lower()
    for phrase in STALE_PHRASES:
        assert phrase not in text, (
            f"Dockerfile.worker still contains the stale phrase {phrase!r}; "
            "pydantic-settings and sqlalchemy are declared in pyproject.toml"
        )


def test_dockerfile_comment_states_deps_are_declared() -> None:
    """The fixed comment must acknowledge both deps live in pyproject.toml."""
    text = _dockerfile_text()
    comment_block = "\n".join(
        line for line in text.splitlines() if line.lstrip().startswith("#")
    ).lower()
    assert "pyproject.toml" in comment_block, (
        "Dockerfile.worker comments no longer mention pyproject.toml; "
        "expected an accurate statement about declared runtime deps"
    )
    assert "declared" in comment_block or "present" in comment_block, (
        "Dockerfile.worker comment must state that pydantic-settings/sqlalchemy "
        "are declared in pyproject.toml (not absent from it)"
    )


def test_pyproject_declares_pydantic_settings_and_sqlalchemy() -> None:
    """P1-deps: both runtime deps must be declared in project metadata."""
    deps = _declared_dependencies()
    assert "pydantic-settings" in deps, (
        "pydantic-settings must be declared in pyproject.toml dependencies; "
        "opendoc_ai.config imports it"
    )
    assert "sqlalchemy" in deps, (
        "sqlalchemy must be declared in pyproject.toml dependencies; "
        "opendoc_ai.db imports it"
    )


def test_worker_install_line_names_both_packages() -> None:
    """The image build must still name both packages explicitly."""
    installs = _pip_install_lines()
    assert installs, "Dockerfile.worker must contain a pip install instruction"
    joined = " ".join(installs)
    assert re.search(r"pip install[^\n]*\s\.(\s|$)", joined), (
        "expected 'pip install .' to install the project itself"
    )
    assert "pydantic-settings" in joined, (
        "worker install line must keep an explicit pydantic-settings package name"
    )
    assert "sqlalchemy" in joined, (
        "worker install line must keep an explicit sqlalchemy package name"
    )


def test_comment_and_install_line_agree_about_declared_deps() -> None:
    """Guard against a comment that says 'declared' while the install drops them."""
    text = _dockerfile_text()
    comment_mentions_declared = any(
        "declared" in line.lower() or "present" in line.lower()
        for line in text.splitlines()
        if line.lstrip().startswith("#")
    )
    install_line = " ".join(_pip_install_lines())
    if comment_mentions_declared:
        assert "pydantic-settings" in install_line and "sqlalchemy" in install_line, (
            "comment claims deps are declared but install line does not name them"
        )
