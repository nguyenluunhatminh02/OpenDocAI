"""Packaging extras declared in ``pyproject.toml``.

Static checks only (tomllib parse) — no network, no installs. Pins the
optional-dependencies map so extras like ``rabbitmq`` cannot regress
silently.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"


def _optional_dependencies() -> dict[str, list[str]]:
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)
    return data["project"]["optional-dependencies"]


def test_pyproject_declares_rabbitmq_extra() -> None:
    extras = _optional_dependencies()
    assert "rabbitmq" in extras, (
        "pyproject [project.optional-dependencies] must declare a rabbitmq extra"
    )
    reqs = extras["rabbitmq"]
    assert reqs, "rabbitmq extra must not be empty"
    assert any(r.startswith("pika") for r in reqs), (
        f"rabbitmq extra must depend on pika; got {reqs}"
    )
