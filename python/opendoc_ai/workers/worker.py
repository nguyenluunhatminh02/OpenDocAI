"""Background worker loop.

Claims queued runs from the database, executes the pipeline, writes artifacts
(upsert by ``(processing_run_id, artifact_type)``), and updates run state.

At-least-once semantics: a crash mid-run leaves the run in ``processing``; on
startup, stale ``processing`` runs are re-queued (see ``requeue_stale``).
"""

from __future__ import annotations

import json
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, ProcessingRun
from opendoc_ai.db.repository import add_artifact, claim_next_run, ensure_workspace
from opendoc_ai.pipeline import run_pipeline
from opendoc_ai.storage.local import LocalObjectStore

ARTIFACT_MIME = {
    "canonical_document": "application/json",
    "markdown": "text/markdown",
    "manifest": "application/json",
}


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
    with get_session() as session:
        run = claim_next_run(session)
        if run is None:
            return False
        run_id = run.id
        version_id = run.document_version_id
        from opendoc_ai.db.models import DocumentVersion

        version = session.get(DocumentVersion, version_id)
        if version is None:
            run.status = "failed"
            run.error_code = "INVALID_FILE"
            run.error_message_safe = "Document version missing."
            return True
        source_key = version.source_object_key
        document_id = version.document_id

    with tempfile.TemporaryDirectory(prefix="opendoc_job_") as tmpdir:
        try:
            source_bytes = store.get(source_key)
            suffix = Path(source_key).suffix or ".pdf"
            local = Path(tmpdir) / f"source{suffix}"
            local.write_bytes(source_bytes)

            result = run_pipeline(
                local,
                document_id=document_id,
                processing_run_id=run_id,
                settings=settings,
            )

            artifact_types: dict[str, str] = {}
            for artifact_type, payload in result.artifacts.items():
                key = f"runs/{run_id}/{artifact_type}"
                mime = ARTIFACT_MIME.get(artifact_type, "application/octet-stream")
                store.put(key, payload, content_type=mime)
                artifact_types[artifact_type] = key

            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is None:
                    return True
                for artifact_type, key in artifact_types.items():
                    payload = result.artifacts[artifact_type]
                    add_artifact(
                        session,
                        run_id=run_id,
                        artifact_type=artifact_type,
                        object_key=key,
                        mime_type=ARTIFACT_MIME.get(artifact_type, "application/octet-stream"),
                        size_bytes=len(payload),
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
            return True
        except Exception as exc:
            with get_session() as session:
                run = session.get(ProcessingRun, run_id)
                if run is not None:
                    max_attempts = settings.worker_max_attempts
                    if run.attempt < max_attempts:
                        run.status = "queued"
                    else:
                        run.status = "failed"
                    run.error_code = type(exc).__name__.upper()[:64]
                    run.error_message_safe = str(exc)[:500]
                    run.completed_at = datetime.now(timezone.utc)
            return True


def run_forever() -> None:
    settings = get_settings()
    init_db()
    with get_session() as session:
        ensure_workspace(session)
        requeue_stale(session)
    store = LocalObjectStore(settings.data_dir / "objects")
    while True:
        worked = process_one(store)
        if not worked:
            time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    run_forever()
