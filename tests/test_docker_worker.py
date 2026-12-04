"""Static checks for infra/docker/Dockerfile.worker.

These tests do not build the image (no Docker daemon needed); they assert the
contract the worker image must honour: slim Python 3.12 base, project install,
the ``python -m opendoc_ai.workers.worker`` entrypoint, a non-root user, no
published port, and OPENDOC_* passthrough defaults.
"""

from __future__ import annotations

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "infra" / "docker" / "Dockerfile.worker"


def _text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _instructions() -> list[str]:
    """Return non-comment, non-empty instruction lines, joined continuations."""
    lines: list[str] = []
    buffer = ""
    for raw in _text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        lines.append(buffer.strip())
        buffer = ""
    if buffer.strip():
        lines.append(buffer.strip())
    return lines


def test_dockerfile_exists_and_is_utf8() -> None:
    assert DOCKERFILE.is_file(), f"missing {DOCKERFILE}"
    assert _text().strip(), "Dockerfile.worker is empty"


def test_base_image_is_slim_python_312() -> None:
    from_lines = [line for line in _instructions() if line.upper().startswith("FROM ")]
    assert from_lines, "no FROM instruction"
    base = from_lines[0].split()[1].lower()
    assert base == "python:3.12-slim"


def test_entrypoint_runs_worker_module() -> None:
    entrypoints = [line for line in _instructions() if line.upper().startswith("ENTRYPOINT ")]
    assert len(entrypoints) == 1, "expected exactly one ENTRYPOINT"
    entrypoint = entrypoints[0]
    assert "python" in entrypoint
    assert "-m" in entrypoint
    assert "opendoc_ai.workers.worker" in entrypoint


def test_project_is_installed() -> None:
    text = _text()
    assert "COPY python ./python" in text, "python package tree must be copied"
    pip_installs = [
        line for line in _instructions() if "pip install" in line and re.search(r"pip install[^\n]*\s\.(\s|$)", line)
    ]
    assert pip_installs, "expected 'pip install .' to install the project"
    install_line = " ".join(pip_installs)
    # Runtime deps used by config/db but absent from pyproject dependencies.
    assert "pydantic-settings" in install_line
    assert "sqlalchemy" in install_line


def test_runs_as_non_root_user() -> None:
    user_lines = [line for line in _instructions() if line.upper().startswith("USER ")]
    assert user_lines, "Dockerfile must switch to a non-root USER"
    user = user_lines[-1].split(maxsplit=1)[1].strip().lower()
    assert user not in {"root", "0", "0:0", "root:root"}


def test_no_exposed_port() -> None:
    assert not any(line.upper().startswith("EXPOSE ") for line in _instructions()), (
        "worker must not EXPOSE a port"
    )


def test_opendoc_env_passthrough_defaults() -> None:
    text = _text()
    for key in (
        "OPENDOC_DATA_DIR",
        "OPENDOC_DATABASE_URL",
        "OPENDOC_WORKER_ENABLED",
        "OPENDOC_WORKER_POLL_INTERVAL_SECONDS",
        "OPENDOC_WORKER_MAX_ATTEMPTS",
    ):
        assert key in text, f"missing OPENDOC_* passthrough default: {key}"
    assert "ENV " in text
