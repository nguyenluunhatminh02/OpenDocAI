"""Background worker loop (Master Plan §17.3 isolation).

Claims queued runs from the database, executes the pipeline inside a sandboxed
child process (``security.sandbox.run_with_limits``: RLIMIT memory/CPU,
wall-clock hard-kill, fresh process per job), writes artifacts (upsert by
``(processing_run_id, artifact_type)``), and updates run state.

Architecture note (Master Plan §9.2): workers should not own control-plane
schema — the plan says the Python worker does not write PostgreSQL. Current
design writes DB directly (``ProcessingRun`` / ``Document`` / ``Artifact``)
because this MVP has no separate control-plane writer; ADR pending — see
``docs/decisions/`` (ADR-002 covers the DB-backed queue tradeoff).

At-least-once semantics: a crash mid-run leaves the run in ``processing``;
stale ``processing`` runs are re-queued (see ``requeue_stale``) on startup
and periodically from inside the ``run_forever`` loop (see
``periodic_requeue``) so a long-lived worker also recovers runs orphaned by
a mid-loop crash of a sibling process.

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
from opendoc_ai.api.metrics import get_metrics_registry
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import add_artifact, claim_next_run, ensure_workspace
from opendoc_ai.observability.errors import classify_exception, is_valid_error_code
from opendoc_ai.observability.logging import configure_logging, get_logger, log_event
from opendoc_ai.pipeline import run_pipeline as _run_pipeline
from opendoc_ai.queue.base import build_envelope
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

# §19.4 codes that describe a terminal condition on the input itself —
# retrying cannot succeed, so the run must fail immediately.
PERMANENT_ERROR_CODES = frozenset(
    {
        "INVALID_FILE",
        "PASSWORD_PROTECTED",
        "UNSUPPORTED_FORMAT",
        "PAGE_LIMIT_EXCEEDED",
    }
)

_logger = get_logger(__name__)

# Consecutive failure counts keyed by (processing_run_id, sha256). In-process
# state; the DB attempt counter bounds retries across worker restarts.
_failure_counts: dict[tuple[str, str], int] = {}

# §9.4 worker→API routing keys (events.md / Master Plan §9.4).
_ROUTING_KEY_BY_EVENT: dict[str, str] = {
    "document.process.progress": "job.progress",
    "document.process.succeeded": "job.succeeded",
    "document.process.failed": "job.failed",
}

# Optional publish hook for §9.4 events: ``publisher(envelope: dict) -> None``.
# Set by ``run_forever`` when RabbitMQ is available; None (DB-queue MVP) means
# events are log-only at INFO — see docs/architecture/events.md.
_event_publisher = None


def _emit_process_event(event_type: str, processing_run_id: str, **fields) -> None:
    """Emit a §9.4 worker→API event via structured logs (and MQ if hooked).

    Always calls ``log_event`` with ``event_type`` as the event name so the
    contract is greppable in logs even when no broker is configured. When a
    publish hook is installed (RabbitMQ path), the same payload is also
    published under the matching routing key (``job.progress`` / …).
    """
    log_event(
        _logger,
        event_type,
        processing_run_id=processing_run_id,
        **fields,
    )
    if _event_publisher is None:
        return
    envelope = build_envelope(event_type, processing_run_id, **fields)
    try:
        _event_publisher(envelope)
    except Exception as exc:  # never fail the job on a log/publish hiccup
        log_event(
            _logger,
            "worker.event_publish_failed",
            _level=logging.WARNING,
            processing_run_id=processing_run_id,
            event_type=event_type,
            error=str(exc)[:200],
        )


class SandboxError(RuntimeError):
    """The sandboxed child failed (timeout, resource limit, crash, exception)."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _classify_sandbox_error(message: str) -> str:
    """Map a sandbox failure message to a §19.4 taxonomy code."""
    if message.startswith("TIMEOUT"):
        return "PARSER_TIMEOUT"
    if message.startswith("CPU_LIMIT") or message.startswith("KILLED") or "MemoryError" in message:
        return "RESOURCE_LIMIT_EXCEEDED"
    return "INTERNAL_ERROR"


def classify_job_error(exc: BaseException) -> str:
    """Map an exception to a §19.4 taxonomy code.

    Priority:
    1. ``SandboxError.code`` (already a taxonomy code from ``_classify_sandbox_error``).
    2. Exceptions carrying a ``.code`` attribute that is a valid taxonomy code
       (e.g. ``ValidationError`` raised inside the pipeline).
    3. ``classify_exception`` from the observability module (registered mappings).
    4. Fallback to ``INTERNAL_ERROR`` for anything unknown.
    """
    if isinstance(exc, SandboxError):
        return exc.code
    code = getattr(exc, "code", None)
    if isinstance(code, str) and is_valid_error_code(code):
        return code
    return classify_exception(exc)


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


# How often the run_forever loop re-checks for stale ``processing`` runs.
# Time-based (monotonic clock) rather than iteration-count-based so the
# cadence holds regardless of how busy the loop is.
_REQUEUE_INTERVAL_SECONDS = 60.0


def maybe_requeue_stale(
    last_requeue_at: float,
    *,
    now: float | None = None,
    interval_seconds: float = _REQUEUE_INTERVAL_SECONDS,
) -> tuple[bool, float]:
    """Periodic stale-run sweep for the ``run_forever`` loop.

    Runs ``requeue_stale`` (a cheap query over ``processing`` rows) at most
    once per ``interval_seconds`` of monotonic time. Extracted from the loop
    so tests can drive a tick without entering the infinite loop.

    Returns ``(ran, new_last_requeue_at)``: ``ran`` is True when the sweep
    executed this tick, and the caller stores the returned timestamp for the
    next tick.
    """
    now = time.monotonic() if now is None else now
    if now - last_requeue_at < interval_seconds:
        return False, last_requeue_at
    with get_session() as session:
        count = requeue_stale(session)
    if count:
        log_event(_logger, "worker.requeue_stale", count=count)
    return True, now


def _apply_run_overrides(settings: Settings, config_json: str | None) -> Settings:
    """Build a per-run Settings with FR-008 overrides from ``config_json``.

    Only whitelisted pipeline knobs are applied (pipeline_profile is passed
    separately to ``run_pipeline``). Malformed or unknown keys are ignored so
    a bad payload can never take the worker down.
    """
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


def process_one(store: LocalObjectStore) -> bool:
    settings = get_settings()
    metrics = get_worker_metrics()
    with get_session() as session:
        run = claim_next_run(session)
        if run is None:
            return False
        run_id = run.id
        version_id = run.document_version_id
        run_config_json = run.config_json
        pipeline_profile = run.pipeline_profile

        version = session.get(DocumentVersion, version_id)
        if version is None:
            run.status = "failed"
            run.error_code = "INVALID_FILE"
            run.error_message_safe = "Document version missing."
            metrics.record_job_started()
            metrics.record_job_failed()
            get_metrics_registry().record_job_failed()
            _emit_process_event(
                "document.process.failed",
                run_id,
                status="failed",
                error_code="INVALID_FILE",
                error_message_safe="Document version missing.",
                attempt=run.attempt,
                retryable=False,
                failed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )
            return True
        source_key = version.source_object_key
        document_id = version.document_id
        sha256 = version.sha256
        claimed_attempt = run.attempt
        claimed_stage = run.stage or "routing"
        claimed_completed_pages = run.completed_pages or 0
        claimed_total_pages = run.total_pages or 0

    # FR-008: apply per-run config overrides (enable_ocr / render_dpi /
    # render_page_images) for this claimed run only. When config_json carries
    # a pipeline_profile it wins over the column (it is the full override set
    # persisted by /process).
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
        "worker.job_claimed",
        processing_run_id=run_id,
        document_id=document_id,
        sha256=sha256,
    )
    # §9.4 progress event at claim (stage routing until the pipeline reports more).
    _emit_process_event(
        "document.process.progress",
        run_id,
        stage=claimed_stage,
        completed_pages=claimed_completed_pages,
        total_pages=claimed_total_pages,
        attempt=claimed_attempt,
        status="processing",
        updated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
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
                    settings=run_settings,
                    pipeline_profile=pipeline_profile,
                )
                ok, payload = True, result
            else:
                ok, payload = run_with_limits(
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
                    get_metrics_registry().record_job_succeeded()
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
            get_metrics_registry().record_job_succeeded()
            metrics.record_pages_processed(pages)
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "worker.job_succeeded",
                processing_run_id=run_id,
                status=final_status,
                pages=pages,
            )
            _emit_process_event(
                "document.process.succeeded",
                run_id,
                status=final_status,
                artifact_keys=artifact_types,
                warnings=list(getattr(result, "warnings", []) or []),
                metrics_json=json.dumps(result.quality.metrics),
                quality_status=result.quality.status,
                completed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                stage="done",
                completed_pages=pages,
                total_pages=pages,
                attempt=claimed_attempt,
            )
            return True
        except Exception as exc:
            failures = _failure_counts.get(poison_key, 0) + 1
            _failure_counts[poison_key] = failures
            poison = failures >= _poison_threshold()
            error_code = classify_job_error(exc)
            recorded_code = error_code
            fail_status = "queued"
            fail_message = str(exc)[:500]
            fail_attempt = claimed_attempt
            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is not None:
                    max_attempts = settings.worker_max_attempts
                    if error_code in PERMANENT_ERROR_CODES:
                        # Terminal input condition: retrying cannot succeed.
                        run.status = "failed"
                        run.error_code = error_code
                        run.error_message_safe = str(exc)[:500]
                    elif poison:
                        recorded_code = "POISON_MESSAGE"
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
                    fail_status = run.status
                    fail_message = run.error_message_safe or str(exc)[:500]
                    fail_attempt = run.attempt
                    if run.status == "failed":
                        # Mirror the success path: keep the parent Document from
                        # being stuck at "processing" when the run fails.
                        doc = session.get(Document, document_id)
                        if doc is not None:
                            doc.status = "failed"
                        _failure_counts.pop(poison_key, None)
            metrics.record_job_failed()
            get_metrics_registry().record_job_failed()
            metrics.record_duration("job", (time.monotonic() - job_started) * 1000.0)
            log_event(
                _logger,
                "worker.job_failed",
                _level=logging.WARNING,
                processing_run_id=run_id,
                sha256=sha256,
                failure_count=failures,
                poison=poison,
                error_code=recorded_code,
                error=str(exc)[:500],
            )
            _emit_process_event(
                "document.process.failed",
                run_id,
                status=fail_status,
                error_code=recorded_code,
                error_message_safe=fail_message,
                attempt=fail_attempt,
                retryable=fail_status == "queued",
                failed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )
            return True


def _try_rabbitmq_queue(settings: Settings):
    """Return a live RabbitMqQueue when configured+available, else None.

    Prefers ``queue/rabbitmq.py`` when ``OPENDOC_RABBITMQ_URL`` is set and
    pika is importable; any failure logs and returns None so the caller falls
    back to the DB claim path (which must keep working).
    """
    if not settings.rabbitmq_url:
        return None
    try:
        from opendoc_ai.queue.rabbitmq import RabbitMqQueue, available
    except Exception as exc:
        log_event(
            _logger,
            "worker.rabbitmq_unavailable",
            _level=logging.WARNING,
            error_code="QUEUE_UNAVAILABLE",
            error=str(exc)[:200],
        )
        return None
    if not available():
        log_event(
            _logger,
            "worker.rabbitmq_unavailable",
            _level=logging.WARNING,
            error_code="QUEUE_UNAVAILABLE",
            reason="pika missing or OPENDOC_RABBITMQ_URL unset",
        )
        return None
    try:
        queue = RabbitMqQueue(url=settings.rabbitmq_url)
        # Probe the connection once so we can fall back before entering the loop.
        queue._ensure_channel()
        log_event(
            _logger,
            "worker.rabbitmq_preferred",
            queue=settings.rabbitmq_queue,
        )
        return queue
    except Exception as exc:
        log_event(
            _logger,
            "worker.rabbitmq_fallback_db",
            _level=logging.WARNING,
            error_code="QUEUE_CONNECT_FAILED",
            error=str(exc)[:200],
        )
        return None


def run_forever() -> None:
    settings = get_settings()
    configure_logging()
    init_db()
    with get_session() as session:
        ensure_workspace(session)
        requeue_stale(session)
    # Startup sweep just ran; start the periodic clock from now so the first
    # in-loop sweep happens one interval later (not immediately).
    last_requeue_at = time.monotonic()
    from opendoc_ai.storage.factory import get_store
    store = get_store()
    log_event(
        _logger,
        "worker.started",
        poll_interval_seconds=settings.worker_poll_interval_seconds,
    )

    # Prefer RabbitMQ consume when OPENDOC_RABBITMQ_URL is set (ADR-006);
    # on any mid-loop failure, close the queue and fall back to DB polling.
    global _event_publisher
    mq = _try_rabbitmq_queue(settings)
    if mq is not None:
        # Publish §9.4 worker→API events via queue.publish when RabbitMQ is live.
        def _publish_event(envelope: dict) -> None:
            event_type = str(envelope.get("event_type") or "")
            routing_key = _ROUTING_KEY_BY_EVENT.get(event_type, settings.rabbitmq_queue)
            mq.publish(routing_key, envelope)

        _event_publisher = _publish_event
    else:
        _event_publisher = None
        if settings.rabbitmq_url:
            log_event(
                _logger,
                "worker.rabbitmq_fallback_db",
                _level=logging.WARNING,
                error_code="QUEUE_FALLBACK",
                reason="using DB claim path",
            )

    while True:
        worked = False
        if mq is not None:
            try:
                from opendoc_ai.workers.queue_consumer import handle_payload

                queue_name = settings.rabbitmq_queue

                def _handler(payload: dict) -> None:
                    handle_payload(store, payload)

                # Non-blocking-ish drain: only consume when messages are waiting
                # so the DB claim path stays responsive for API-enqueued runs.
                depth = mq.depth(queue_name)
                if depth:
                    mq.consume(queue_name, _handler, max_messages=int(depth))
                    worked = True
            except Exception as exc:
                log_event(
                    _logger,
                    "worker.rabbitmq_fallback_db",
                    _level=logging.WARNING,
                    error_code="QUEUE_CONSUME_FAILED",
                    error=str(exc)[:200],
                )
                try:
                    mq.close()
                except Exception:
                    pass
                mq = None
                _event_publisher = None

        # Periodic stale-run sweep: runs left in ``processing`` by a crash
        # are returned to ``queued`` without waiting for a worker restart.
        _requeue_ran, last_requeue_at = maybe_requeue_stale(last_requeue_at)

        if not worked:
            worked = process_one(store)
        if not worked:
            time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    run_forever()