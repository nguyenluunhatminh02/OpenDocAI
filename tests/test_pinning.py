"""Tests for the pinned dependency snapshot (``requirements.lock``).

The lock file is a dev-reproducibility artifact produced by ``uv pip freeze``.
These tests assert that it exists, that it pins every runtime dependency
declared in ``pyproject.toml``, that it contains no editable/external ``-e``
install lines, and that it carries the header comment explaining it is a dev
snapshot rather than the published install path.

Parsing is purely static (reading files) — no network, no installs.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"
LOCK_FILE = REPO_ROOT / "requirements.lock"

# PEP 503 name normalization: lowercase, runs of -_. collapsed to a single "-".
_NORMALIZE_RE = re.compile(r"[-_.]+")
# Leading distribution name of a requirement string (stops at any specifier,
# environment marker, or extra: ">=", "==", "<", ">", ";", "[", "(", space).
_REQ_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _normalize(name: str) -> str:
    return _NORMALIZE_RE.sub("-", name.strip()).lower()


def _requirement_name(spec: str) -> str:
    """Extract just the distribution name from a requirement specifier."""
    match = _REQ_NAME_RE.match(spec.strip())
    assert match, f"cannot parse a package name from requirement: {spec!r}"
    return match.group(0)


def _load_pyproject() -> dict:
    with PYPROJECT.open("rb") as fh:
        return tomllib.load(fh)


def _declared_dependency_names() -> list[str]:
    """Return normalized names from ``[project].dependencies``."""
    data = _load_pyproject()
    raw: list[str] = data.get("project", {}).get("dependencies", [])
    return [_normalize(_requirement_name(item)) for item in raw]


def _lock_pin_map() -> dict[str, str]:
    """Parse ``requirements.lock`` into ``{normalized_name: version}``.

    Comment lines and blank lines are ignored. Non-comment, non-blank lines
    that are not ``name==version`` pins (e.g. editable ``-e`` lines) are
    collected separately by ``_editable_lines`` — here they are skipped so the
    pin map only reflects real pins.
    """
    pins: dict[str, str] = {}
    for line in LOCK_FILE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "==" not in stripped:
            continue
        name, _, version = stripped.partition("==")
        pins[_normalize(name)] = version.strip()
    return pins


def _raw_lines() -> list[str]:
    return LOCK_FILE.read_text(encoding="utf-8").splitlines()


def _editable_lines() -> list[str]:
    """Return any ``-e``/``--editable`` lines (should be none)."""
    found: list[str] = []
    for line in _raw_lines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        if re.match(r"^-{1,2}e\b", stripped) or stripped.startswith("--editable"):
            found.append(stripped)
    return found


def test_requirements_lock_exists() -> None:
    assert LOCK_FILE.is_file(), (
        f"{LOCK_FILE} is missing — run "
        "`uv pip freeze > requirements.lock` from the repo root"
    )


def test_lock_pins_every_pyproject_dependency() -> None:
    declared = _declared_dependency_names()
    assert declared, "pyproject [project].dependencies is empty — test is misconfigured"

    pins = _lock_pin_map()
    missing = [name for name in declared if name not in pins]
    assert not missing, (
        f"requirements.lock does not pin these pyproject dependencies: {missing}"
    )


def test_lock_pins_have_exact_versions() -> None:
    """Every dependency entry in the lock must carry a non-empty version."""
    pins = _lock_pin_map()
    empty = [name for name, version in pins.items() if not version]
    assert not empty, f"requirements.lock has pins with empty versions: {empty}"


def test_lock_contains_no_external_editable_lines() -> None:
    editable = _editable_lines()
    assert not editable, (
        "requirements.lock must not contain editable/external -e install lines: "
        f"{editable}"
    )


def test_lock_has_header_comment_about_dev_snapshot() -> None:
    header_lines = [
        line for line in _raw_lines()[:10] if line.strip().startswith("#")
    ]
    header = "\n".join(header_lines).lower()
    assert header, "requirements.lock is missing a leading header comment"
    assert "dev" in header and "reproducib" in header, (
        "header should state this is a dev snapshot for reproducibility; got:\n"
        + "\n".join(header_lines)
    )
    assert "not the published install path" in header, (
        "header should state this is not the published install path; got:\n"
        + "\n".join(header_lines)
    )
