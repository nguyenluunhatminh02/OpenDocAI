"""Background worker loop (Master Plan §17.3 isolation).

Claims queued runs from the database, executes the pipeline inside a sandboxed
child process (``security.sandbox.run_with_limits``: RLIMIT memory/CPU,
wall-clock hard-kill, fresh process per job), writes artifacts (upsert by
``(processing_run_id, artifact_type)``), and updates run state.

At-least-once semantics: a crash mid-run leaves the run in ``processing``; on
startup, stale ``processing`` runs are re-queued (see ``requeue_stale``).

Poison detection: repeated failures on the same ``(processing_run_id, sha256)``
stop reparse and mark the run ``failed`` with ``POISON_MESSAGE``.

Sandbox limits are read per job from the environment (config.py is shared and
not extended here):
- OPENDOC_WORKER_TIMEOUT_SECONDS   (default 300)
- OPENDOC_WORKER_MAX_MEMORY_MB     (default 4096)
- OPENDOC_WORKER_MAX_CPU_SECONDS   (default 300)
- OPENDOC_WORKER_POISON_THRESHOLD  (default 2 consecutive failures)
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from opendoc_ai.config import Settings, get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import add_artifact, claim_next_run, ensure_workspace
from opendoc_ai.observability.logging import configure_logging, get_logger, log_event
from opendoc_ai.pipeline import run_pipeline as _run_pipeline
from opendoc_ai.security.sandbox import run_with_limits
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers.metrics import get_worker_metrics

# Keep a module-level name for backward-compat (tests may monkeypatch it) and
# a stable reference to detect monkeypatching.
run_pipeline = _run_pipeline
_ORIGINAL_RUN_PIPELINE = _run_pipeline

ARTIFACT_MIME = {
    "canonical_document": "application/json",
    "markdown": "text/markdown",
    "manifest": "application/json",
}

_DEFAULT_TIMEOUT_S = 300.0
_DEFAULT_MAX_MEMORY_MB = 4096
_DEFAULT_MAX_CPU_SECONDS = 300
_DEFAULT_POISON_THRESHOLD = 2

_logger = get_logger(__name__)

# Consecutive failure counts keyed by (processing_run_id, sha256). In-process
# state; the DB attempt counter bounds retries across worker restarts.
_failure_counts: dict[tuple[str, str], int] = {}


class SandboxError(RuntimeError):
    """The sandboxed child failed (timeout, resource limit, crash, exception)."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _classify_sandbox_error(message: str) -> str:
    if message.startswith("TIMEOUT"):
        return "SANDBOX_TIMEOUT"
    if message.startswith("CPU_LIMIT") or message.startswith("KILLED") or "MemoryError" in message:
        return "RESOURCE_LIMIT_EXCEEDED"
    return "PIPELINE_ERROR"


def _sandbox_limits() -> dict[str, object]:
    return {
        "timeout_s": float(os.environ.get("OPENDOC_WORKER_TIMEOUT_SECONDS", _DEFAULT_TIMEOUT_S)),
        "max_memory_mb": int(os.environ.get("OPENDOC_WORKER_MAX_MEMORY_MB", _DEFAULT_MAX_MEMORY_MB)),
        "max_cpu_seconds": int(os.environ.get("OPENDOC_WORKER_MAX_CPU_SECONDS", _DEFAULT_MAX_CPU_SECONDS)),
    }


def _poison_threshold() -> int:
    return int(os.environ.get("OPENDOC_WORKER_POISON_THRESHOLD", _DEFAULT_POISON_THRESHOLD))


def _pipeline_child(
    source_path: str,
    *,
    document_id: str,
    processing_run_id: str,
    settings: Settings,
):
    """Module-level, picklable entry point executed inside the sandbox child."""
    return _run_pipeline(
        Path(source_path),
        document_id=document_id,
        processing_run_id=processing_run_id,
        settings=settings,
    )


def requeue_stale(session, *, older_than_seconds: int = 600) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=older_than_seconds)
    count = 0
    for run in session.query(ProcessingRun).filter(ProcessingRun.status == "processing"):
        started = run.started_at
        if started is not None and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if started is None or started < cutoff:
            max_attempts = get_settings().worker_max_attempts
            if run.attempt >= max_attempts:
                run.status = "failed"
                run.error_code = "RESOURCE_LIMIT_EXCEEDED"
                run.error_message_safe = "Exceeded max attempts after worker restart."
            else:
                run.status = "queued"
            count += 1
    return count


def process_one(store: LocalObjectStore) -> bool:
    settings = get_settings()
    metrics = get_worker_metrics()
    with get_session() as session:
        run = claim_next_run(session)
        if run is None:
            return False
        run_id = run.id
        version_id = run.document_version_id

        version = session.get(DocumentVersion, version_id)
        if version is None:
            run.status = "failed"
            run.error_code = "INVALID_FILE"
            run.error_message_safe = "Document version missing."
            metrics.record_job_started()
            metrics.record_job_failed()
            return True
        source_key = version.source_object_key
        document_id = version.document_id
        sha256 = version.sha256

    metrics.record_job_started()
    log_event(
        _logger,
        "worker.job_claimed",
        processing_run_id=run_id,
        document_id=document_id,
        sha256=sha256,
    )
    job_started = time.monotonic()
    poison_key = (run_id, sha256)

    with tempfile.TemporaryDirectory(prefix="opendoc_job_") as tmpdir:
        try:
            source_bytes = store.get(source_key)
            suffix = Path(source_key).suffix or ".pdf"
            local = Path(tmpdir) / f"source{suffix}"
            local.write_bytes(source_bytes)

            pipeline_started = time.monotonic()
            # Test seam: an in-process replacement of ``run_pipeline``
            # (monkeypatch) is honored directly because spawned children
            # re-import the module and cannot see the patch. Production never
            # replaces it, so real runs always use the sandboxed child.
            if run_pipeline is not _ORIGINAL_RUN_PIPELINE:
                result = run_pipeline(
                    local,
                    document_id=document_id,
                    processing_run_id=run_id,
                    settings=settings,
                )
                ok, payload = True, result
            else:
                ok, payload = run_with_limits(
                    _pipeline_child,
                    str(local),
                    document_id=document_id,
                    processing_run_id=run_id,
                    settings=settings,
                    tmpdir=tmpdir,
                    **_sandbox_limits(),
                )
            metrics.record_duration("pipeline", (time.monotonic() - pipeline_started) * 1000.0)
            if not ok:
                message = str(payload)
                raise SandboxError(message, _classify_sandbox_error(message))
            result = payload

            artifact_types: dict[str, str] = {}
            for artifact_type, payload_bytes in result.artifacts.items():
                key = f"runs/{run_id}/{artifact_type}"
                mime = ARTIFACT_MIME.get(artifact_type, "application/octet-stream")
                store.put(key, payload_bytes, content_type=mime)
                artifact_types[artifact_type] = key

            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is None:
                    metrics.record_job_succeeded()
                    metrics.record_pages_processed(len(result.document.pages))
                    metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
                    return True
                for artifact_type, key in artifact_types.items():
                    payload_bytes = result.artifacts[artifact_type]
                    add_artifact(
                        session,
                        run_id=run_id,
                        artifact_type=artifact_type,
                        object_key=key,
                        mime_type=ARTIFACT_MIME.get(artifact_type, "application/octet-stream"),
                        size_bytes=len(payload_bytes),
                    )
                run.result_key = artifact_types["canonical_document"]
                run.status = "succeeded" if result.quality.status == "succeeded" else result.quality.status
                run.stage = "done"
                run.completed_pages = len(result.document.pages)
                run.total_pages = len(result.document.pages)
                run.metrics_json = json.dumps(result.quality.metrics)
                run.completed_at = datetime.now(timezone.utc)
                doc = session.get(Document, document_id)
                if doc is not None:
                    doc.status = run.status
                final_status = run.status

            _failure_counts.pop(poison_key, None)
            pages = len(result.document.pages)
            metrics.record_job_succeeded()
            metrics.record_pages_processed(pages)
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "worker.job_succeeded",
                processing_run_id=run_id,
                status=final_status,
                pages=pages,
            )
            return True
        except Exception as exc:
            failures = _failure_counts.get(poison_key, 0) + 1
            _failure_counts[poison_key] = failures
            poison = failures >= _poison_threshold()
            error_code = exc.code if isinstance(exc, SandboxError) else type(exc).__name__.upper()[:64]
            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is not None:
                    max_attempts = settings.worker_max_attempts
                    if poison:
                        run.status = "failed"
                        run.error_code = "POISON_MESSAGE"
                        run.error_message_safe = (
                            f"Repeated failures for same (processing_run_id, sha256); "
                            f"reparse stopped. Last error: {str(exc)[:300]}"
                        )
                    elif run.attempt < max_attempts:
                        run.status = "queued"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    else:
                        run.status = "failed"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    run.completed_at = datetime.now(timezone.utc)
                    if run.status == "failed":
                        _failure_counts.pop(poison_key, None)
            metrics.record_job_failed()
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "worker.job_failed",
                _level=logging.WARNING,
                processing_run_id=run_id,
                sha256=sha256,
                failure_count=failures,
                poison=poison,
                error_code="POISON_MESSAGE" if poison else error_code,
                error=str(exc)[:500],
            )
            return True


def run_forever() -> None:
    settings = get_settings()
    configure_logging()
    init_db()
    with get_session() as session:
        ensure_workspace(session)
        requeue_stale(session)
    store = LocalObjectStore(settings.data_dir / "objects")
    log_event(
        _logger,
        "worker.started",
        poll_interval_seconds=settings.worker_poll_interval_seconds,
    )
    while True:
        worked = process_one(store)
        if not worked:
            time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    run_forever()