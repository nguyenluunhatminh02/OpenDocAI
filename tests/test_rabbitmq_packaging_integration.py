"""Integration tests for RabbitMQ packaging and availability.

These tests verify that the rabbitmq optional dependency is properly declared
and that the RabbitMQ module handles missing dependencies gracefully. They
would FAIL if the packaging fix (adding rabbitmq = ["pika>=1.3"] to
pyproject.toml) were reverted, or if the error-handling logic in
opendoc_ai.queue.rabbitmq were weakened.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"


def test_rabbitmq_extra_declares_pika_with_minimum_version() -> None:
    """The rabbitmq extra must declare pika>=1.3 (not just 'pika').

    This pins the minimum version requirement so that a regression to
    'rabbitmq = ["pika"]' (without version constraint) would fail.
    """
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)

    extras = data["project"]["optional-dependencies"]
    assert "rabbitmq" in extras, "rabbitmq extra must be declared"

    reqs = extras["rabbitmq"]
    assert len(reqs) >= 1, "rabbitmq extra must have at least one requirement"

    # Find the pika requirement
    pika_reqs = [r for r in reqs if r.startswith("pika")]
    assert len(pika_reqs) == 1, f"Expected exactly one pika requirement, got {pika_reqs}"

    pika_req = pika_reqs[0]
    # Must have version constraint
    assert ">=" in pika_req or "==" in pika_req or ">" in pika_req, (
        f"pika requirement must specify minimum version, got: {pika_req}"
    )
    # Extract version number
    version_part = pika_req.split(">=")[1] if ">=" in pika_req else pika_req.split(">")[1]
    major, minor = version_part.split(".")[:2]
    assert int(major) >= 1, f"pika major version must be >= 1, got {major}"
    if int(major) == 1:
        assert int(minor) >= 3, f"pika minor version must be >= 3 when major is 1, got {minor}"


def test_load_pika_returns_module_or_none() -> None:
    """_load_pika() must return the pika module or None, never raise."""
    from opendoc_ai.queue.rabbitmq import _load_pika

    result = _load_pika()
    # In this test environment, pika is installed, so result should be the module
    if result is not None:
        # Verify it's actually the pika module
        assert hasattr(result, "BlockingConnection"), (
            "_load_pika() must return the actual pika module"
        )
        assert hasattr(result, "URLParameters"), (
            "pika module must expose URLParameters"
        )


def test_load_pika_handles_import_error(monkeypatch) -> None:
    """_load_pika() must return None when pika import fails, not raise."""
    from opendoc_ai.queue import rabbitmq

    # Simulate pika not being installed by making import raise ImportError
    original_import = __builtins__.__import__ if hasattr(__builtins__, "__import__") else __import__

    def mock_import(name, *args, **kwargs):
        if name == "pika":
            raise ImportError("No module named 'pika'")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", mock_import)

    # Clear any cached import
    if "pika" in sys.modules:
        monkeypatch.delitem(sys.modules, "pika")

    result = rabbitmq._load_pika()
    assert result is None, "_load_pika() must return None when pika is not importable"


def test_available_false_when_pika_missing_via_monkeypatch(monkeypatch) -> None:
    """available() must return False when _load_pika() returns None."""
    from opendoc_ai.queue import rabbitmq

    monkeypatch.setattr(rabbitmq, "_load_pika", lambda: None)

    assert rabbitmq.available() is False, (
        "available() must be False when pika is not installed"
    )


def test_rabbitmq_queue_constructor_error_message_names_pika(monkeypatch) -> None:
    """RabbitMqQueue() must raise RuntimeError mentioning 'pika' when pika is missing."""
    from opendoc_ai.queue.rabbitmq import RabbitMqQueue

    monkeypatch.setattr(
        "opendoc_ai.queue.rabbitmq._load_pika",
        lambda: None
    )

    with pytest.raises(RuntimeError) as exc_info:
        RabbitMqQueue()

    error_msg = str(exc_info.value).lower()
    assert "pika" in error_msg, (
        f"Error message must mention 'pika', got: {exc_info.value}"
    )


def test_rabbitmq_queue_constructor_error_message_names_url_when_pika_present(monkeypatch) -> None:
    """When pika is present but URL is missing, error must mention OPENDOC_RABBITMQ_URL."""
    from opendoc_ai.queue.rabbitmq import RabbitMqQueue, _load_pika

    # Skip if pika is not actually installed
    if _load_pika() is None:
        pytest.skip("pika not installed")

    # Ensure no URL is set
    monkeypatch.delenv("OPENDOC_RABBITMQ_URL", raising=False)

    # Clear settings cache
    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Mock _rabbitmq_url to return None
    monkeypatch.setattr(
        "opendoc_ai.queue.rabbitmq._rabbitmq_url",
        lambda: None
    )

    with pytest.raises(RuntimeError) as exc_info:
        RabbitMqQueue()

    error_msg = str(exc_info.value)
    assert "OPENDOC_RABBITMQ_URL" in error_msg, (
        f"Error must mention OPENDOC_RABBITMQ_URL when pika is present, got: {error_msg}"
    )


def test_pyproject_rabbitmq_extra_is_not_empty() -> None:
    """The rabbitmq extra must declare at least one dependency."""
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)

    extras = data["project"]["optional-dependencies"]
    assert "rabbitmq" in extras
    assert len(extras["rabbitmq"]) > 0, "rabbitmq extra must not be empty"


def test_rabbitmq_module_exports_expected_symbols() -> None:
    """The rabbitmq module must export the expected public API."""
    from opendoc_ai.queue import rabbitmq

    # These must be importable
    assert hasattr(rabbitmq, "available")
    assert hasattr(rabbitmq, "RabbitMqQueue")
    assert hasattr(rabbitmq, "_load_pika")
    assert hasattr(rabbitmq, "DEFAULT_EXCHANGE")

    # available must be callable
    assert callable(rabbitmq.available)

    # RabbitMqQueue must be a class
    assert isinstance(rabbitmq.RabbitMqQueue, type)


def test_pika_version_in_lock_file_matches_pyproject() -> None:
    """Verify that requirements.lock pins a pika version compatible with pyproject."""
    lock_file = REPO_ROOT / "requirements.lock"
    if not lock_file.exists():
        pytest.skip("requirements.lock not found")

    # Read pyproject to get minimum version
    with PYPROJECT.open("rb") as fh:
        data = tomllib.load(fh)

    extras = data["project"]["optional-dependencies"]
    pika_req = [r for r in extras["rabbitmq"] if r.startswith("pika")][0]

    # Extract minimum version from requirement (e.g., "pika>=1.3" -> "1.3")
    min_version = pika_req.split(">=")[1] if ">=" in pika_req else None

    if min_version is None:
        pytest.skip("No minimum version constraint found")

    # Read lock file
    lock_content = lock_file.read_text()

    # Find pika line in lock file
    pika_lines = [line for line in lock_content.split("\n") if line.strip().startswith("pika==")]

    if not pika_lines:
        pytest.skip("pika not found in requirements.lock")

    # Extract locked version
    locked_version = pika_lines[0].split("==")[1].strip()

    # Parse versions
    min_parts = [int(x) for x in min_version.split(".")]
    locked_parts = [int(x) for x in locked_version.split(".")]

    # Locked version must be >= minimum version
    assert locked_parts >= min_parts, (
        f"Locked pika version {locked_version} must be >= minimum {min_version}"
    )
