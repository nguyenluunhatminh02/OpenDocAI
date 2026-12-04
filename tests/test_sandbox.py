"""Tests for the process-level sandbox helpers."""

from __future__ import annotations

import time

import pytest

from opendoc_ai.security.sandbox import run_with_limits, validate_object_key


def _fast_function() -> str:
    """A trivial callable that returns immediately."""
    return "ok"


def _sleeping_function(seconds: float) -> str:
    """Sleeps for ``seconds`` -- used to exercise the timeout path."""
    time.sleep(seconds)
    return "should-not-reach"


def _boom_function() -> None:
    """Raises an exception -- must be module-level to be picklable under spawn."""
    raise RuntimeError("kaboom")


class TestRunWithLimits:
    def test_fast_function_succeeds(self) -> None:
        ok, result = run_with_limits(_fast_function, timeout_s=5.0)
        assert ok is True
        assert result == "ok"

    def test_sleeping_function_times_out(self) -> None:
        ok, error = run_with_limits(_sleeping_function, 3.0, timeout_s=0.5)
        assert ok is False
        assert isinstance(error, str)
        assert "TIMEOUT" in error

    def test_exception_in_child_is_reported(self) -> None:
        ok, error = run_with_limits(_boom_function, timeout_s=5.0)
        assert ok is False
        assert "RuntimeError" in error
        assert "kaboom" in error

    def test_invalid_timeout_raises(self) -> None:
        with pytest.raises(ValueError):
            run_with_limits(_fast_function, timeout_s=0)


class TestValidateObjectKey:
    def test_valid_key_passes_through(self) -> None:
        assert validate_object_key("validated/ws/doc/source.pdf") == "validated/ws/doc/source.pdf"

    def test_absolute_path_rejected(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_object_key("/etc/passwd")
        assert "ABSOLUTE_KEY" in str(exc.value)

    def test_parent_traversal_rejected(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_object_key("../etc/passwd")
        assert "TRAVERSAL" in str(exc.value)

    def test_inner_traversal_rejected(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_object_key("foo/../../etc/passwd")
        assert "TRAVERSAL" in str(exc.value)

    def test_empty_key_rejected(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_object_key("")
        assert "EMPTY_KEY" in str(exc.value)

    def test_null_byte_rejected(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_object_key("foo\x00bar")
        assert "NULL_BYTE" in str(exc.value)
