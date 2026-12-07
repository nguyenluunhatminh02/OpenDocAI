"""Queue consumer: processes payloads from a message queue (Master Plan §9.3–§9.5).

This module bridges the gap between the queue protocol (in-memory fake,
RabbitMQ, etc.) and the worker's processing logic. The :func:`handle_payload`
function receives a §9.4 envelope, looks up the corresponding
``ProcessingRun`` by ``processing_run_id``, and executes the same pipeline
logic as :func:`opendoc_ai.workers.worker.process_one`.

Unlike ``process_one`` (which claims the next queued run via FIFO ordering),
``handle_payload`` targets a specific run by ID. This is the consumer-side
handler that a queue backend (e.g. ``RabbitMqQueue.consume``) invokes for
each delivered message.
"""

from __future__ import annotations

import json
import logging
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import add_artifact
from opendoc_ai.observability.errors import classify_exception, is_valid_error_code
from opendoc_ai.observability.logging import get_logger, log_event
from opendoc_ai.pipeline import run_pipeline as _run_pipeline
from opendoc_ai.security.sandbox import run_with_limits
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers.metrics import get_worker_metrics
from opendoc_ai.workers.worker import SandboxError, PERMANENT_ERROR_CODES

# Keep a module-level name for backward-compat (tests may monkeypatch it) and
# a stable reference to detect monkeypatching.
run_pipeline = _run_pipeline
_ORIGINAL_RUN_PIPELINE = _run_pipeline

ARTIFACT_MIME = {
    "canonical_document": "application/json",
    "markdown": "text/markdown",
    "manifest": "application/json",
}

_logger = get_logger(__name__)


def classify_job_error(exc: BaseException) -> str:
    """Map an exception to a §19.4 taxonomy code (same logic as worker.py)."""
    if isinstance(exc, SandboxError):
        return exc.code
    code = getattr(exc, "code", None)
    if isinstance(code, str) and is_valid_error_code(code):
        return code
    return classify_exception(exc)


def _classify_sandbox_error(message: str) -> str:
    """Map a sandbox failure message to a §19.4 taxonomy code."""
    if message.startswith("TIMEOUT"):
        return "PARSER_TIMEOUT"
    if message.startswith("CPU_LIMIT") or message.startswith("KILLED") or "MemoryError" in message:
        return "RESOURCE_LIMIT_EXCEEDED"
    return "INTERNAL_ERROR"


def _sandbox_limits() -> dict[str, object]:
    import os

    return {
        "timeout_s": float(os.environ.get("OPENDOC_WORKER_TIMEOUT_SECONDS", 300.0)),
        "max_memory_mb": int(os.environ.get("OPENDOC_WORKER_MAX_MEMORY_MB", 4096)),
        "max_cpu_seconds": int(os.environ.get("OPENDOC_WORKER_MAX_CPU_SECONDS", 300)),
    }


def _pipeline_child(
    source_path: str,
    *,
    document_id: str,
    processing_run_id: str,
    settings,
    pipeline_profile: str | None = None,
):
    """Module-level, picklable entry point executed inside the sandbox child."""
    return _run_pipeline(
        Path(source_path),
        document_id=document_id,
        processing_run_id=processing_run_id,
        settings=settings,
        pipeline_profile=pipeline_profile,
    )


def _apply_run_overrides(settings, config_json: str | None):
    """Build a per-run Settings with FR-008 overrides from ``config_json``."""
    if not config_json:
        return settings
    try:
        config = json.loads(config_json)
    except (TypeError, ValueError):
        return settings
    if not isinstance(config, dict) or not config:
        return settings
    update: dict[str, object] = {}
    if isinstance(config.get("enable_ocr"), bool):
        update["enable_ocr"] = config["enable_ocr"]
    if isinstance(config.get("render_dpi"), int) and not isinstance(config.get("render_dpi"), bool):
        dpi = config["render_dpi"]
        if 72 <= dpi <= 600:
            update["render_dpi"] = dpi
    if isinstance(config.get("render_page_images"), bool):
        update["render_page_images"] = config["render_page_images"]
    if not update:
        return settings
    return settings.model_copy(update=update)


def handle_payload(store: LocalObjectStore, payload: dict) -> bool:
    """Process a single queue payload by looking up the run by ``processing_run_id``.

    This is the consumer-side handler that a queue backend invokes for each
    delivered message. It reuses the same pipeline execution, artifact upsert,
    and run state update logic as :func:`opendoc_ai.workers.worker.process_one`.

    Args:
        store: Object store for reading source bytes and writing artifacts.
        payload: A §9.4 envelope dict with at minimum ``processing_run_id``.

    Returns:
        ``True`` if the run was processed (successfully or with a recorded
        failure), ``False`` if the run could not be found or the payload was
        invalid.
    """
    run_id = payload.get("processing_run_id")
    if not run_id or not isinstance(run_id, str):
        log_event(
            _logger,
            "queue_consumer.invalid_payload",
            _level=logging.WARNING,
            error_code="MISSING_PROCESSING_RUN_ID",
        )
        return False

    settings = get_settings()
    metrics = get_worker_metrics()

    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        if run is None:
            log_event(
                _logger,
                "queue_consumer.run_not_found",
                _level=logging.WARNING,
                processing_run_id=run_id,
            )
            return False

        # Guard against redelivery: only transition when the run is in a
        # state that legitimately needs processing. Mirrors claim_next_run
        # semantics (which filters on status=="queued").
        current_status = run.status
        if current_status == "succeeded":
            # Already done — ack the redelivered message, do not reprocess.
            log_event(
                _logger,
                "queue_consumer.run_already_succeeded",
                processing_run_id=run_id,
            )
            return True
        if current_status == "processing":
            # Another consumer is working on it — ack to remove from queue,
            # but do not steal the run.
            log_event(
                _logger,
                "queue_consumer.run_already_processing",
                processing_run_id=run_id,
            )
            return True
        if current_status not in ("queued", "failed"):
            # Unknown/terminal state — ack to avoid redelivery loops.
            log_event(
                _logger,
                "queue_consumer.run_unexpected_status",
                processing_run_id=run_id,
                status=current_status,
            )
            return True

        version = session.get(DocumentVersion, run.document_version_id)
        if version is None:
            run.status = "failed"
            run.error_code = "INVALID_FILE"
            run.error_message_safe = "Document version missing."
            run.completed_at = datetime.now(timezone.utc)
            metrics.record_job_started()
            metrics.record_job_failed()
            return True

        source_key = version.source_object_key
        document_id = version.document_id
        sha256 = version.sha256
        run_config_json = run.config_json
        pipeline_profile = run.pipeline_profile

        # Mark as processing (similar to claim_next_run)
        run.status = "processing"
        run.attempt += 1
        run.started_at = datetime.now(timezone.utc)

    # FR-008: apply per-run config overrides
    run_settings = _apply_run_overrides(settings, run_config_json)
    if run_config_json:
        try:
            _cfg = json.loads(run_config_json)
            if isinstance(_cfg, dict) and isinstance(_cfg.get("pipeline_profile"), str):
                _profile = _cfg["pipeline_profile"].strip()
                if _profile:
                    pipeline_profile = _profile
        except (TypeError, ValueError):
            pass

    metrics.record_job_started()
    log_event(
        _logger,
        "queue_consumer.job_claimed",
        processing_run_id=run_id,
        document_id=document_id,
        sha256=sha256,
    )
    job_started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="opendoc_job_") as tmpdir:
        try:
            source_bytes = store.get(source_key)
            suffix = Path(source_key).suffix or ".pdf"
            local = Path(tmpdir) / f"source{suffix}"
            local.write_bytes(source_bytes)

            pipeline_started = time.monotonic()
            # Test seam: an in-process replacement of ``run_pipeline``
            # (monkeypatch) is honored directly because spawned children
            # re-import the module and cannot see the patch.
            if run_pipeline is not _ORIGINAL_RUN_PIPELINE:
                result = run_pipeline(
                    local,
                    document_id=document_id,
                    processing_run_id=run_id,
                    settings=run_settings,
                    pipeline_profile=pipeline_profile,
                )
                ok, payload_result = True, result
            else:
                ok, payload_result = run_with_limits(
                    _pipeline_child,
                    str(local),
                    document_id=document_id,
                    processing_run_id=run_id,
                    settings=run_settings,
                    pipeline_profile=pipeline_profile,
                    tmpdir=tmpdir,
                    **_sandbox_limits(),
                )
            metrics.record_duration("pipeline", (time.monotonic() - pipeline_started) * 1000.0)
            if not ok:
                message = str(payload_result)
                raise RuntimeError(message)
            result = payload_result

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

            pages = len(result.document.pages)
            metrics.record_job_succeeded()
            metrics.record_pages_processed(pages)
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "queue_consumer.job_succeeded",
                processing_run_id=run_id,
                status=final_status,
                pages=pages,
            )
            return True
        except Exception as exc:
            error_code = classify_job_error(exc)
            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is not None:
                    max_attempts = settings.worker_max_attempts
                    if error_code in PERMANENT_ERROR_CODES:
                        # Terminal input condition: retrying cannot succeed.
                        run.status = "failed"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    elif run.attempt >= max_attempts:
                        run.status = "failed"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    else:
                        run.status = "queued"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    run.completed_at = datetime.now(timezone.utc)
                    if run.status == "failed":
                        # Mirror the success path: keep the parent Document from
                        # being stuck at "processing" when the run fails.
                        doc = session.get(Document, document_id)
                        if doc is not None:
                            doc.status = "failed"
            metrics.record_job_failed()
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "queue_consumer.job_failed",
                _level=logging.WARNING,
                processing_run_id=run_id,
                sha256=sha256,
                error_code=error_code,
                error=str(exc)[:500],
            )
            return True
