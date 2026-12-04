"""Static tests for ``infra/docker/Dockerfile.api``.

These tests parse the Dockerfile as text and assert the contract the rest of
the project relies on: python 3.12-slim base, uvicorn entrypoint on 0.0.0.0:8000,
non-root user, /healthz healthcheck, and installation from ``pyproject.toml``.

No Docker daemon is required — the tests run in the normal pytest suite.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "infra" / "docker" / "Dockerfile.api"


@pytest.fixture(scope="module")
def dockerfile_text() -> str:
    """Return the raw Dockerfile contents, failing clearly if it is missing."""
    assert DOCKERFILE.exists(), (
        f"Expected Dockerfile at {DOCKERFILE}; cannot run Dockerfile contract tests."
    )
    return DOCKERFILE.read_text(encoding="utf-8")


def _join_continuations(text: str) -> str:
    """Collapse backslash-newline continuations so regexes see one logical line."""
    return re.sub(r"\\\s*\n", " ", text)


class TestDockerfileExists:
    """The file must be present and non-empty."""

    def test_dockerfile_is_present(self) -> None:
        assert DOCKERFILE.exists(), f"Missing {DOCKERFILE}"
        assert DOCKERFILE.is_file(), f"{DOCKERFILE} is not a regular file"

    def test_dockerfile_is_not_empty(self, dockerfile_text: str) -> None:
        assert len(dockerfile_text.strip()) > 0


class TestBaseImage:
    """The runtime base image must be python:3.12-slim."""

    def test_uses_python_312_slim(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        # Find the *final* FROM (the runtime stage). The runtime stage is the
        # one that is NOT aliased with `AS build`.
        froms = re.findall(r"(?im)^FROM\s+([^\s]+)(?:\s+AS\s+\S+)?", joined)
        assert froms, "Dockerfile contains no FROM instruction"
        runtime_base = froms[-1]
        assert runtime_base.startswith("python:3.12"), (
            f"Runtime base image must be python:3.12-slim, got {runtime_base!r}"
        )
        assert "slim" in runtime_base, (
            f"Runtime base image must be the -slim variant, got {runtime_base!r}"
        )


class TestInstallation:
    """The project must be installed from pyproject.toml via pip."""

    def test_copies_pyproject_toml(self, dockerfile_text: str) -> None:
        assert re.search(r"(?m)^COPY\s+pyproject\.toml\b", dockerfile_text), (
            "Dockerfile must COPY pyproject.toml into the image"
        )

    def test_copies_python_source_tree(self, dockerfile_text: str) -> None:
        # Either `COPY python/ ...` or `COPY python ./python` is acceptable.
        assert re.search(r"(?m)^COPY\s+python/?\b", dockerfile_text), (
            "Dockerfile must COPY the python/ source tree into the image"
        )

    def test_runs_pip_install(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        assert re.search(r"(?m)^\s*RUN\s+.*\bpip\s+install\b", joined), (
            "Dockerfile must run `pip install` to install the project"
        )


class TestEntrypoint:
    """The container must run uvicorn on 0.0.0.0:8000 serving the FastAPI app."""

    def test_exposes_port_8000(self, dockerfile_text: str) -> None:
        assert re.search(r"(?m)^EXPOSE\s+8000\b", dockerfile_text), (
            "Dockerfile must EXPOSE 8000"
        )

    def test_cmd_runs_uvicorn_on_all_interfaces(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        assert re.search(r"(?m)^\s*CMD\s+.*uvicorn\b", joined), (
            "Dockerfile CMD must invoke uvicorn"
        )
        assert re.search(
            r"(?m)^\s*CMD\s+.*opendoc_ai\.api\.app:app\b", joined
        ), "uvicorn must serve the opendoc_ai.api.app:app application"
        assert re.search(r"0\.0\.0\.0", joined), (
            "uvicorn must bind to 0.0.0.0 so the container is reachable"
        )
        assert re.search(r"--port[\"'\s,]+8000|--port\",?\s*\"?8000", joined) or re.search(
            r"\"--port\",\s*\"8000\"", joined
        ), "uvicorn must listen on port 8000"


class TestSecurity:
    """The container must not run as root."""

    def test_runs_as_non_root_user(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        user_matches = re.findall(r"(?m)^\s*USER\s+(\S+)", joined)
        assert user_matches, "Dockerfile must set a USER"
        last_user = user_matches[-1].lower()
        assert last_user != "root", "Runtime USER must not be root"
        assert last_user in {"opendoc", "nonroot", "app", "appuser"} or last_user.isdigit() is False, (
            f"Unexpected non-root USER {last_user!r}"
        )


class TestHealthcheck:
    """The image must declare a HEALTHCHECK hitting /healthz."""

    def test_healthcheck_is_declared(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        assert re.search(r"(?m)^\s*HEALTHCHECK\s+", joined), (
            "Dockerfile must declare a HEALTHCHECK"
        )

    def test_healthcheck_hits_healthz(self, dockerfile_text: str) -> None:
        joined = _join_continuations(dockerfile_text)
        assert "/healthz" in joined, (
            "HEALTHCHECK must query the /healthz endpoint exposed by app.py"
        )


class TestNoMissingReferences:
    """The Dockerfile must not reference files that do not exist in the repo."""

    @pytest.mark.parametrize(
        "rel_path",
        [
            "pyproject.toml",
            "python",
        ],
    )
    def test_referenced_paths_exist(self, rel_path: str) -> None:
        target = REPO_ROOT / rel_path
        assert target.exists(), (
            f"Dockerfile references {rel_path!r} but it is missing from the repo"
        )
