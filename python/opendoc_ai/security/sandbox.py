"""Process-level sandbox helpers (Master Plan §17.3).

Provides:
- ``run_with_limits``: run a callable in a fresh child process with a
  wall-clock timeout, an optional virtual-memory cap (``RLIMIT_AS``) and an
  optional CPU-time cap (``RLIMIT_CPU``). The child is hard-killed (SIGKILL)
  on timeout. Every call spawns a new process that exits after one job, so no
  state is recycled between jobs ("recycle per job").
- ``validate_object_key``: reject object keys that escape the store root
  (absolute paths, ``..`` segments, empty strings).

Network egress, seccomp and read-only rootfs are deployment-level controls
(see infra/docker/Dockerfile.worker); this module provides the process +
RLIMIT layer that works on a plain host as well.

The module imports without heavy optional dependencies.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import platform
import queue
import signal
import time
import traceback
from typing import Any, Callable


def _set_memory_limit(max_memory_mb: int | None) -> None:
    """Apply a virtual-memory cap inside the child process (Linux only).

    On non-Linux platforms this is a no-op so the module stays cross-platform.
    """
    if max_memory_mb is None:
        return
    if platform.system() != "Linux":
        return
    try:
        import resource  # imported lazily; POSIX only
    except ImportError:
        return
    limit_bytes = int(max_memory_mb) * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, limit_bytes))
    except (ValueError, OSError):
        # Best-effort: if the kernel refuses, continue without the cap.
        return


def _set_cpu_limit(max_cpu_seconds: int | None) -> None:
    """Apply a CPU-time cap inside the child process (Linux only).

    Soft limit sends SIGXCPU (default action: terminate); the hard limit one
    second later guarantees SIGKILL even if the child traps SIGXCPU.
    """
    if max_cpu_seconds is None:
        return
    if platform.system() != "Linux":
        return
    try:
        import resource
    except ImportError:
        return
    soft = int(max_cpu_seconds)
    if soft <= 0:
        return
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (soft, soft + 1))
    except (ValueError, OSError):
        return


def _worker(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    out_queue: "mp.Queue[Any]",
    max_memory_mb: int | None,
    max_cpu_seconds: int | None,
    tmpdir: str | None,
) -> None:
    """Child entry point. Runs ``func`` and pushes the result (or error) out."""
    if tmpdir:
        os.environ["TMPDIR"] = tmpdir
        import tempfile

        tempfile.tempdir = None
    _set_memory_limit(max_memory_mb)
    _set_cpu_limit(max_cpu_seconds)
    try:
        result = func(*args, **kwargs)
        out_queue.put(("ok", result))
    except BaseException as exc:  # we must surface any failure
        # Traceback objects are not picklable; send a string representation.
        tb = traceback.format_exc()
        out_queue.put(("error", f"{type(exc).__name__}: {exc}\n{tb}"))


def _hard_kill(proc: "mp.process.BaseProcess") -> None:
    """SIGKILL the child and reap it; escalate defensively if needed."""
    try:
        proc.kill()
    except (ProcessLookupError, OSError, AttributeError):
        try:
            proc.terminate()
        except (ProcessLookupError, OSError):
            pass
    proc.join(timeout=2.0)
    if proc.is_alive():  # pragma: no cover - defensive
        try:
            os.kill(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError, TypeError):
            pass
        proc.join(timeout=2.0)


def run_with_limits(
    func: Callable[..., Any],
    *args: Any,
    timeout_s: float,
    max_memory_mb: int | None = None,
    max_cpu_seconds: int | None = None,
    tmpdir: str | None = None,
    **kwargs: Any,
) -> tuple[bool, Any]:
    """Run ``func(*args, **kwargs)`` in a fresh child process with hard limits.

    Parameters
    ----------
    func:
        A picklable callable. Lambdas and closures over non-picklable state
        will fail to start; that is intentional -- the sandbox needs to
        serialize the work into a fresh process.
    timeout_s:
        Wall-clock budget in seconds. The child is hard-killed (SIGKILL on
        POSIX) if it exceeds this budget.
    max_memory_mb:
        Optional virtual-memory cap (``RLIMIT_AS``) applied inside the child.
        Ignored on non-Linux platforms.
    max_cpu_seconds:
        Optional CPU-time cap (``RLIMIT_CPU``) applied inside the child.
        Ignored on non-Linux platforms.
    tmpdir:
        Optional per-job temporary directory; exported as ``TMPDIR`` inside
        the child so scratch files stay in the job's lifecycle.

    Returns
    -------
    ``(True, result)`` on success, ``(False, error_string)`` on timeout,
    resource-limit violation, crash, or any exception raised by ``func``.
    Each call uses a brand-new process: nothing is reused between jobs.
    """
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    ctx = mp.get_context("spawn")
    out_queue: "mp.Queue[Any]" = ctx.Queue()
    proc = ctx.Process(
        target=_worker,
        args=(func, args, kwargs, out_queue, max_memory_mb, max_cpu_seconds, tmpdir),
        daemon=True,
    )
    proc.start()
    deadline = time.monotonic() + timeout_s
    outcome: tuple[bool, Any] | None = None

    try:
        # Poll the result queue instead of join()-then-get: a large payload
        # can fill the pipe, and joining first would deadlock the feeder.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _hard_kill(proc)
                outcome = (False, f"TIMEOUT: exceeded {timeout_s}s")
                break
            try:
                kind, payload = out_queue.get(timeout=min(0.05, remaining))
            except queue.Empty:
                if proc.is_alive():
                    continue
                # Child exited; brief grace period for the pipe to flush.
                try:
                    kind, payload = out_queue.get(timeout=0.2)
                except queue.Empty:
                    exitcode = proc.exitcode
                    if exitcode is not None and exitcode < 0:
                        sig = -exitcode
                        if sig == getattr(signal, "SIGXCPU", -1):
                            outcome = (
                                False,
                                f"CPU_LIMIT: exceeded {max_cpu_seconds}s CPU time (signal {sig})",
                            )
                        else:
                            outcome = (False, f"KILLED: signal {sig}")
                    else:
                        outcome = (False, "UNKNOWN: child exited without producing a result")
                    break
            outcome = (kind == "ok", payload)
            break
    finally:
        if proc.is_alive():
            _hard_kill(proc)
        proc.join(timeout=2.0)
        try:
            out_queue.close()
            out_queue.join_thread()
        except (OSError, ValueError):
            pass
        try:
            proc.close()
        except (OSError, ValueError):
            pass

    assert outcome is not None
    return outcome


def validate_object_key(key: str) -> str:
    """Validate an object-store key.

    Rejects:
    - empty strings
    - absolute paths (leading ``/``)
    - any ``..`` / ``.`` path segment (directory traversal)
    - keys containing null bytes

    Returns the original ``key`` on success so callers can chain calls.
    Raises ``ValueError`` with a stable code-prefixed message on failure.
    """
    if not isinstance(key, str):
        raise ValueError(f"INVALID_KEY_TYPE: expected str, got {type(key).__name__}")
    if not key:
        raise ValueError("EMPTY_KEY: object key must not be empty")
    if "\x00" in key:
        raise ValueError("NULL_BYTE: object key must not contain NUL")
    if key.startswith("/"):
        raise ValueError(f"ABSOLUTE_KEY: object key must be relative, got {key!r}")
    # Split on both separators to catch mixed usage.
    for segment in key.replace("\\", "/").split("/"):
        if segment in {"..", "."}:
            raise ValueError(
                f"TRAVERSAL: object key contains reserved segment {segment!r} in {key!r}"
            )
    return key