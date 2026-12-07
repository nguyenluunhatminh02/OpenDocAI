"""Regression: parent Document must not stay stuck at ``processing`` on failure.

Covers the gap where ``worker.process_one`` / ``queue_consumer.handle_payload``
marked the ``ProcessingRun`` as ``failed`` but never updated the parent
``Document.status`` (the success path already mirrors ``doc.status = run.status``).

- Worker: a failing pipeline run (poison / max-attempts exhausted) must set
  ``Document.status == "failed"``.
- Queue consumer: same gap in ``handle_payload``.
- Retries that leave the run ``queued`` must NOT flip the document to failed.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun, Workspace
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import queue_consumer as qc_module
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "2")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("OPENDOC_WORKER_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_MEMORY_MB", "256")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_CPU_SECONDS", "5")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()
    get_worker_metrics().reset()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _ingest(store: LocalObjectStore, name: str = "simple.pdf", *, doc_status: str = "processing"):
    data = (FIXTURES / name).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = f"sources/{name}"
    store.put(key, data, content_type="application/pdf")

    with get_session() as session:
        ws = session.query(Workspace).filter(Workspace.name == "default").one()
        doc = Document(
            workspace_id=ws.id,
            display_name=name,
            mime_type="application/pdf",
            file_size_bytes=len(data),
            sha256=sha,
            status=doc_status,
        )
        session.add(doc)
        session.flush()
        version = DocumentVersion(
            document_id=doc.id,
            version_number=1,
            source_object_key=key,
            sha256=sha,
            page_count=0,
        )
        session.add(version)
        session.flush()
        run = ProcessingRun(
            document_version_id=version.id,
            workspace_id=ws.id,
            pipeline_profile="balanced-v1",
            engine_name="pipeline",
            engine_version="0.1.0",
            status="queued",
        )
        session.add(run)
        session.flush()
        run_id = run.id
        doc_id = doc.id
    return run_id, doc_id


def _status(run_id: str, doc_id: str) -> tuple[str, str | None, str]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        doc = session.get(Document, doc_id)
        return run.status, run.error_code, doc.status


def _fail_sandbox(func, *args, **kwargs):
    return (False, "RuntimeError: deterministic pipeline crash")


class TestWorkerDocumentStatusOnFailure:
    def test_poison_failure_marks_document_failed(self, env, monkeypatch):
        """Two consecutive failures (poison) must mark both run and document failed."""
        store = env
        run_id, doc_id = _ingest(store)
        monkeypatch.setattr(worker_module, "run_with_limits", _fail_sandbox)

        # First failure: run re-queued, document must stay processing (retry pending).
        assert worker_module.process_one(store) is True
        s1, _, doc1 = _status(run_id, doc_id)
        assert s1 == "queued"
        assert doc1 == "processing"

        # Second failure: poison -> run failed -> document failed.
        assert worker_module.process_one(store) is True
        s2, code2, doc2 = _status(run_id, doc_id)
        assert s2 == "failed"
        assert code2 == "POISON_MESSAGE"
        assert doc2 == "failed"

    def test_max_attempts_exhaustion_marks_document_failed(self, env, monkeypatch):
        """When attempts are exhausted (no poison path), document must also fail."""
        store = env
        # Threshold high enough that poison never triggers; max_attempts=2 does.
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
        config.get_settings.cache_clear()
        run_id, doc_id = _ingest(store)
        monkeypatch.setattr(worker_module, "run_with_limits", _fail_sandbox)

        assert worker_module.process_one(store) is True
        s1, _, doc1 = _status(run_id, doc_id)
        assert s1 == "queued"
        assert doc1 == "processing"

        assert worker_module.process_one(store) is True
        s2, _, doc2 = _status(run_id, doc_id)
        assert s2 == "failed"
        assert doc2 == "failed"

    def test_success_path_still_sets_document_succeeded(self, env, monkeypatch):
        """Sanity: success path continues to mirror run status onto document."""
        from datetime import datetime, timezone

        from opendoc_ai.quality import QualityReport
        from opendoc_ai.schemas import CanonicalDocument, DocumentMeta, Page, Processing

        store = env
        run_id, doc_id = _ingest(store)

        class _Ok:
            def __init__(self):
                self.document = CanonicalDocument(
                    schema_version="1.0",
                    document=DocumentMeta(
                        id="doc_x",
                        source_name="x.pdf",
                        mime_type="application/pdf",
                        sha256="0" * 64,
                        page_count=1,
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
                            page_number=1,
                            width=100.0,
                            height=100.0,
                            bbox_reference="crop_box",
                            applied_rotation_deg=0,
                            deskew_angle_deg=0.0,
                            render_dpi=None,
                            rendered_image_key=None,
                            elements=[],
                        )
                    ],
                    warnings=[],
                    artifacts=[],
                )
                self.quality = QualityReport(status="succeeded", metrics={"pages": 1})
                self.artifacts = {
                    "canonical_document": b"{}",
                    "markdown": b"",
                    "manifest": b"{}",
                }

        monkeypatch.setattr(worker_module, "run_with_limits", lambda *a, **k: (True, _Ok()))
        assert worker_module.process_one(store) is True
        s, _, doc = _status(run_id, doc_id)
        assert s == "succeeded"
        assert doc == "succeeded"


class TestQueueConsumerDocumentStatusOnFailure:
    def _seed(self, store: LocalObjectStore, *, run_id: str, doc_id: str):
        source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
        store.put(source_key, b"%PDF-1.4 fake", content_type="application/pdf")
        with get_session() as session:
            ws = ensure_workspace(session)
            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name=f"{doc_id}.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=13,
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

    def test_handle_payload_failure_marks_document_failed(self, env, monkeypatch):
        """handle_payload must set Document.status=failed when the run fails."""
        store = env
        run_id = self._seed(store, run_id="run_qc_fail", doc_id="doc_qc_fail")
        # attempt starts at 0; handle_payload increments to 1; max_attempts=2
        # so first failure re-queues. Exhaust attempts: run twice, then once more.
        monkeypatch.setattr(qc_module, "run_with_limits", _fail_sandbox)

        assert qc_module.handle_payload(store, {"processing_run_id": run_id}) is True
        s1, _, doc1 = _status(run_id, "doc_qc_fail")
        assert s1 == "queued"
        assert doc1 == "processing"

        assert qc_module.handle_payload(store, {"processing_run_id": run_id}) is True
        s2, _, doc2 = _status(run_id, "doc_qc_fail")
        assert s2 == "failed"
        assert doc2 == "failed"
