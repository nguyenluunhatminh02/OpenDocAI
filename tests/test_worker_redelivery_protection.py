"""Test that handle_payload protects against redelivery of already-completed runs.

This test verifies the fix for the issue where handle_payload unconditionally
set status=processing, causing redelivered messages for succeeded runs to
reprocess the pipeline unnecessarily.

The fix mirrors repository.claim_next_run semantics: only transition when
current status is queued (or failed for retry). If already succeeded or
processing, ack and return without re-running.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.queue.base import QueueProtocol, build_envelope
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import queue_consumer as qc_module
from opendoc_ai.workers.metrics import get_worker_metrics


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Per-test isolated environment: fresh DB, settings, metrics."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("OPENDOC_WORKER_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_MEMORY_MB", "256")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_CPU_SECONDS", "5")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    get_worker_metrics().reset()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _seed_run(store: LocalObjectStore, *, run_id: str, doc_id: str, source_bytes: bytes) -> str:
    """Seed workspace/document/version/run rows and store source bytes."""
    source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
    store.put(source_key, source_bytes, content_type="application/pdf")

    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=len(source_bytes),
                sha256="0" * 64,
                status="processing",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=source_key,
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="queued",
                attempt=0,
                total_pages=1,
            )
        )
    return run_id


def _run_status(run_id: str) -> tuple[str, int]:
    """Return (status, attempt) for the given run_id."""
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status, run.attempt


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult that worker logic accepts."""

    def __init__(self, *, pages: int = 1):
        from opendoc_ai.quality import QualityReport
        from opendoc_ai.schemas import CanonicalDocument, DocumentMeta, Page, Processing

        self.document = CanonicalDocument(
            schema_version="1.0",
            document=DocumentMeta(
                id="doc_x",
                source_name="x.pdf",
                mime_type="application/pdf",
                sha256="0" * 64,
                page_count=pages,
                languages=[],
            ),
            processing=Processing(
                processing_run_id="run_x",
                engine="pipeline",
                engine_version="0.1.0",
                pipeline_profile="balanced-v1",
                started_at=datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
            ),
            pages=[
                Page(
                    page_number=i,
                    width=100.0,
                    height=100.0,
                    bbox_reference="crop_box",
                    applied_rotation_deg=0,
                    deskew_angle_deg=0.0,
                    render_dpi=None,
                    rendered_image_key=None,
                    elements=[],
                )
                for i in range(1, pages + 1)
            ],
            warnings=[],
            artifacts=[],
        )
        self.quality = QualityReport(status="succeeded", metrics={"pages": pages})
        self.artifacts = {"canonical_document": b"{}", "markdown": b"", "manifest": b"{}"}


def test_handle_payload_succeeded_run_does_not_rerun(env, monkeypatch):
    """A payload for an already-succeeded run does not re-run the pipeline.

    This is the critical test for the redelivery protection fix. When a message
    is redelivered for a run that already succeeded, handle_payload should:
    1. Return True (ack the message)
    2. NOT call run_pipeline again
    3. Leave the run status as "succeeded"
    4. NOT increment the attempt counter
    5. NOT record job_started or job_succeeded metrics again
    """
    store = env
    run_id = _seed_run(store, run_id="run_redeliver", doc_id="doc_redeliver", source_bytes=b"%PDF-1.4 fake")

    # Track how many times the pipeline is called
    pipeline_call_count = []

    def fake_run_pipeline(*args, **kwargs):
        pipeline_call_count.append(1)
        return _FakePipelineResult(pages=1)

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    # First call: process the run normally
    payload = build_envelope("document.process.requested", run_id)
    result1 = qc_module.handle_payload(store, payload)

    assert result1 is True
    assert len(pipeline_call_count) == 1, "Pipeline should be called once on first delivery"

    status1, attempt1 = _run_status(run_id)
    assert status1 == "succeeded"
    assert attempt1 == 1

    snap1 = get_worker_metrics().snapshot()["counters"]
    assert snap1["jobs_started"] == 1
    assert snap1["jobs_succeeded"] == 1

    # Second call: simulate redelivery of the same message
    result2 = qc_module.handle_payload(store, payload)

    # Should return True (ack the message)
    assert result2 is True

    # Pipeline should NOT be called again
    assert len(pipeline_call_count) == 1, "Pipeline should NOT be called on redelivery of succeeded run"

    # Status should remain succeeded
    status2, attempt2 = _run_status(run_id)
    assert status2 == "succeeded"
    assert attempt2 == 1, "Attempt counter should NOT be incremented on redelivery"

    # Metrics should NOT be updated again
    snap2 = get_worker_metrics().snapshot()["counters"]
    assert snap2["jobs_started"] == 1, "jobs_started should NOT be incremented on redelivery"
    assert snap2["jobs_succeeded"] == 1, "jobs_succeeded should NOT be incremented on redelivery"


def test_handle_payload_processing_run_does_not_steal(env, monkeypatch):
    """A payload for a run already being processed by another consumer is not stolen.

    When handle_payload sees status="processing", it should ack the message
    (return True) but not take over the run, since another consumer is working on it.
    """
    store = env
    run_id = _seed_run(store, run_id="run_steal", doc_id="doc_steal", source_bytes=b"%PDF-1.4 fake")

    # Manually set the run to "processing" to simulate another consumer claimed it
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        run.status = "processing"
        run.attempt = 1

    pipeline_call_count = []

    def fake_run_pipeline(*args, **kwargs):
        pipeline_call_count.append(1)
        return _FakePipelineResult(pages=1)

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    payload = build_envelope("document.process.requested", run_id)
    result = qc_module.handle_payload(store, payload)

    # Should return True (ack the message)
    assert result is True

    # Pipeline should NOT be called
    assert len(pipeline_call_count) == 0, "Pipeline should NOT be called when another consumer is processing"

    # Status should remain processing (not changed)
    status, attempt = _run_status(run_id)
    assert status == "processing"
    assert attempt == 1, "Attempt counter should NOT be incremented when another consumer is processing"

    # Metrics should NOT be updated
    snap = get_worker_metrics().snapshot()["counters"]
    assert snap["jobs_started"] == 0
    assert snap["jobs_succeeded"] == 0
    assert snap["jobs_failed"] == 0
