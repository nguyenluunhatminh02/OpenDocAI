"""Process-level sandbox helpers.

Provides:
- ``run_with_limits``: run a callable in a child process with a wall-clock
  timeout and (optionally) a virtual-memory cap. Returns ``(ok, result_or_error)``.
- ``validate_object_key``: reject object keys that escape the store root
  (absolute paths, ``..`` segments, empty strings).

The module imports without heavy optional dependencies.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import platform
import queue
import signal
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


def _worker(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    out_queue: "mp.Queue[Any]",
    max_memory_mb: int | None,
) -> None:
    """Child entry point. Runs ``func`` and pushes the result (or error) out."""
    _set_memory_limit(max_memory_mb)
    try:
        result = func(*args, **kwargs)
        out_queue.put(("ok", result))
    except BaseException as exc:  # we must surface any failure
        # Traceback objects are not picklable; send a string representation.
        tb = traceback.format_exc()
        out_queue.put(("error", f"{type(exc).__name__}: {exc}\n{tb}"))


def run_with_limits(
    func: Callable[..., Any],
    *args: Any,
    timeout_s: float,
    max_memory_mb: int | None = None,
    **kwargs: Any,
) -> tuple[bool, Any]:
    """Run ``func(*args, **kwargs)`` in a child process with hard limits.

    Parameters
    ----------
    func:
        A picklable callable. Lambdas and closures over non-picklable state
        will fail to start; that is intentional -- the sandbox needs to
        serialize the work into a fresh process.
    timeout_s:
        Wall-clock budget in seconds. The child is terminated (SIGKILL on
        POSIX) if it exceeds this budget.
    max_memory_mb:
        Optional virtual-memory cap (``RLIMIT_AS``) applied inside the child.
        Ignored on non-Linux platforms.

    Returns
    -------
    ``(True, result)`` on success, ``(False, error_string)`` on timeout,
    memory violation, or any exception raised by ``func``.
    """
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    ctx = mp.get_context("spawn")
    out_queue: "mp.Queue[Any]" = ctx.Queue()
    proc = ctx.Process(
        target=_worker,
        args=(func, args, kwargs, out_queue, max_memory_mb),
        daemon=True,
    )
    proc.start()
    proc.join(timeout_s)

    if proc.is_alive():
        # Hard kill: terminate then escalate to SIGKILL if needed.
        proc.terminate()
        proc.join(timeout=2.0)
        if proc.is_alive():  # pragma: no cover - defensive
            try:
                os.kill(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            proc.join(timeout=2.0)
        # Drain anything the child may have pushed before dying.
        try:
            out_queue.get_nowait()
        except queue.Empty:
            pass
        return (False, f"TIMEOUT: exceeded {timeout_s}s")

    # Child exited -- pull the result.
    try:
        kind, payload = out_queue.get_nowait()
    except queue.Empty:
        # Exit code tells us whether it crashed (e.g. OOM-killed).
        exitcode = proc.exitcode
        if exitcode is not None and exitcode < 0:
            return (False, f"KILLED: signal {-exitcode}")
        return (False, "UNKNOWN: child exited without producing a result")

    if kind == "ok":
        return (True, payload)
    return (False, payload)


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
