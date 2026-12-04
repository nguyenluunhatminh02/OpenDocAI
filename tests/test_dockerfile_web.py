"""Tests for infra/docker/Dockerfile.web.

Validates the multi-stage Dockerfile for apps/web meets the spec:
  - node:20-alpine base
  - multi-stage (deps / builder / runner)
  - lockfile-preferring install (npm ci when package-lock.json exists,
    else npm install)
  - non-root user in the final stage
  - next start listening on 0.0.0.0:3000 in production
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "infra" / "docker" / "Dockerfile.web"


@pytest.fixture(scope="module")
def dockerfile_text() -> str:
    assert DOCKERFILE.is_file(), f"Dockerfile.web missing at {DOCKERFILE}"
    return DOCKERFILE.read_text(encoding="utf-8")


def test_uses_node20_alpine_and_is_multistage(dockerfile_text: str) -> None:
    """Base image must be node:20-alpine and the file must define >=2 FROM stages."""
    from_lines = re.findall(r"^FROM\s+([^\s]+)", dockerfile_text, flags=re.MULTILINE)
    assert from_lines, "No FROM lines found"
    assert all("node:20-alpine" in img for img in from_lines), (
        f"Every stage must use node:20-alpine, got: {from_lines}"
    )
    assert len(from_lines) >= 2, "Expected a multi-stage Dockerfile (>=2 FROM lines)"


def test_lockfile_preferred_install(dockerfile_text: str) -> None:
    """Dockerfile must prefer `npm ci` when package-lock.json exists and
    fall back to `npm install` otherwise."""
    assert "package-lock.json" in dockerfile_text, (
        "Dockerfile must reference package-lock.json for lockfile detection"
    )
    assert "npm ci" in dockerfile_text, (
        "Dockerfile must use `npm ci` when a lockfile is present"
    )
    assert "npm install" in dockerfile_text, (
        "Dockerfile must fall back to `npm install` when no lockfile is present"
    )


def test_non_root_user_and_exposes_3000(dockerfile_text: str) -> None:
    """Final stage must switch to a non-root USER and EXPOSE 3000."""
    users = re.findall(r"^USER\s+(\S+)", dockerfile_text, flags=re.MULTILINE)
    assert users, "No USER directive found"
    last_user = users[-1]
    assert last_user != "root", f"Final stage must run as non-root user, got USER {last_user}"

    exposes = re.findall(r"^EXPOSE\s+(\S+)", dockerfile_text, flags=re.MULTILINE)
    assert "3000" in exposes, f"Expected EXPOSE 3000, got: {exposes}"


def test_runs_next_start_on_0000_3000(dockerfile_text: str) -> None:
    """Production entrypoint must serve Next.js on 0.0.0.0:3000."""
    assert "next start" in dockerfile_text, "Production must use `next start`"
    assert "0.0.0.0" in dockerfile_text, "Must bind to 0.0.0.0"
    # PORT=3000 env or -p 3000 / -p "${PORT:-3000}"
    assert re.search(r"PORT=3000|3000", dockerfile_text), "Must listen on port 3000"
