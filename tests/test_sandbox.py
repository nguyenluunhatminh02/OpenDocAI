"""Tests for the process-level sandbox helpers."""

from __future__ import annotations

import os
import platform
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


def _get_pid() -> int:
    """Module-level (picklable under spawn): report the child's PID."""
    return os.getpid()


def _allocate_huge() -> None:
    """Try to allocate 512 MiB -- must fail under a small RLIMIT_AS cap."""
    bytearray(512 * 1024 * 1024)


def _busy_loop() -> None:
    """Burn CPU forever -- must be killed by RLIMIT_CPU / wall-clock."""
    while True:
        pass


def _tmpdir_value() -> str | None:
    return os.environ.get("TMPDIR")


class TestResourceLimits:
    """Master Plan §17.3: memory/CPU caps, hard-kill, recycle per job."""

    def test_fresh_process_per_job(self) -> None:
        ok1, pid1 = run_with_limits(_get_pid, timeout_s=10.0)
        ok2, pid2 = run_with_limits(_get_pid, timeout_s=10.0)
        assert ok1 is True and ok2 is True
        assert pid1 != pid2, "each job must run in a brand-new process"
        assert pid1 != os.getpid()

    @pytest.mark.skipif(platform.system() != "Linux", reason="RLIMIT_AS is Linux-only")
    def test_memory_cap_blocks_large_allocation(self) -> None:
        # 512 MiB AS lets the interpreter + child imports start; the 512 MiB
        # allocation request still must fail under the cap.
        ok, error = run_with_limits(_allocate_huge, timeout_s=15.0, max_memory_mb=512)
        assert ok is False
        assert "MemoryError" in error

    @pytest.mark.skipif(platform.system() != "Linux", reason="RLIMIT_CPU is Linux-only")
    def test_cpu_cap_kills_busy_loop(self) -> None:
        ok, error = run_with_limits(_busy_loop, timeout_s=15.0, max_cpu_seconds=1)
        assert ok is False
        assert "CPU_LIMIT" in error or "KILLED" in error

    def test_tmpdir_exported_to_child(self, tmp_path) -> None:
        ok, value = run_with_limits(_tmpdir_value, timeout_s=10.0, tmpdir=str(tmp_path))
        assert ok is True
        assert value == str(tmp_path)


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
