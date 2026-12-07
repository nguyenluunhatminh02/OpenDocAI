"""Queue consumer contract tests (Master Plan §9.3–§9.5).

Covers:
- ``handle_payload`` processes a §9.4 envelope by looking up the run via
  ``processing_run_id`` and reusing the worker's claim/process logic.
- An in-memory queue implementing :class:`QueueProtocol` (no pika) can
  publish an envelope for a seeded run, consume it, and assert the run
  succeeded.
- Missing/invalid payloads return ``False`` without crashing.
- Worker metrics are updated by the consumer.

The real sandbox spawns a child process per call (heavy). Tests monkeypatch
``run_with_limits`` to inject deterministic outcomes so the suite stays fast
and cross-platform.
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


# ---------------------------------------------------------------------------
# In-memory queue (same shape as test_queue_rabbitmq.InMemoryQueue)
# ---------------------------------------------------------------------------


class InMemoryQueue:
    """Fake Queue implementing QueueProtocol for contract tests."""

    def __init__(self) -> None:
        self._queues: dict[str, list[dict]] = {}
        self._closed = False

    def publish(self, queue: str, payload: dict) -> None:
        if self._closed:
            raise RuntimeError("queue closed")
        body = json.loads(json.dumps(payload, ensure_ascii=False))
        self._queues.setdefault(queue, []).append(body)

    def consume(
        self,
        queue: str,
        handler,
        *,
        max_messages: int | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("queue closed")
        pending = self._queues.setdefault(queue, [])
        handled = 0
        while pending and (max_messages is None or handled < max_messages):
            handler(pending.pop(0))
            handled += 1

    def depth(self, queue: str) -> int | None:
        if self._closed:
            return None
        return len(self._queues.get(queue, []))

    def close(self) -> None:
        self._closed = True
        self._queues.clear()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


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


def _run_status(run_id: str) -> tuple[str, str | None, str | None]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status, run.error_code, run.error_message_safe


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


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_in_memory_queue_satisfies_protocol() -> None:
    """The in-memory fake must satisfy QueueProtocol."""
    assert isinstance(InMemoryQueue(), QueueProtocol)


def test_handle_payload_processes_seeded_run(env, monkeypatch):
    """Publish an envelope for a seeded run, consume it, assert run succeeded."""
    store = env
    run_id = _seed_run(store, run_id="run_qc_1", doc_id="doc_qc_1", source_bytes=b"%PDF-1.4 fake")

    def fake_run_pipeline(*args, **kwargs):
        return _FakePipelineResult(pages=2)

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    q: QueueProtocol = InMemoryQueue()
    payload = build_envelope(
        "document.process.requested",
        run_id,
        workspace_id="ws_default",
        document_id="doc_qc_1",
        document_version_id="dv_doc_qc_1",
        source_object_key="validated/default/doc_qc_1/dv_doc_qc_1/source.pdf",
        pipeline_profile="balanced-v1",
        attempt=1,
        max_attempts=3,
    )
    q.publish("opendoc.jobs", payload)
    assert q.depth("opendoc.jobs") == 1

    # Consume the envelope via handle_payload
    results = []
    q.consume("opendoc.jobs", lambda p: results.append(qc_module.handle_payload(store, p)), max_messages=1)

    assert len(results) == 1
    assert results[0] is True

    status, error_code, _ = _run_status(run_id)
    assert status == "succeeded"
    assert error_code is None

    snap = get_worker_metrics().snapshot()["counters"]
    assert snap["jobs_started"] == 1
    assert snap["jobs_succeeded"] == 1
    assert snap["jobs_failed"] == 0


def test_handle_payload_missing_run_id_returns_false(env):
    """A payload without processing_run_id returns False."""
    store = env
    result = qc_module.handle_payload(store, {"event_type": "document.process.requested"})
    assert result is False


def test_handle_payload_run_not_found_returns_false(env):
    """A payload referencing a non-existent run returns False."""
    store = env
    payload = build_envelope("document.process.requested", "run_nonexistent")
    result = qc_module.handle_payload(store, payload)
    assert result is False


def test_handle_payload_pipeline_failure_records_error(env, monkeypatch):
    """Pipeline failure marks the run as queued (retry) or failed (max attempts)."""
    store = env
    run_id = _seed_run(store, run_id="run_qc_fail", doc_id="doc_qc_fail", source_bytes=b"%PDF-1.4 fake")

    def fake_run_pipeline(*args, **kwargs):
        raise RuntimeError("simulated pipeline crash")

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    payload = build_envelope("document.process.requested", run_id)
    result = qc_module.handle_payload(store, payload)

    assert result is True
    status, error_code, _ = _run_status(run_id)
    # attempt was incremented to 1, max_attempts is 3, so status should be queued (retry)
    assert status == "queued"
    assert error_code == "INTERNAL_ERROR"

    snap = get_worker_metrics().snapshot()["counters"]
    assert snap["jobs_started"] == 1
    assert snap["jobs_failed"] == 1
    assert snap["jobs_succeeded"] == 0


def test_handle_payload_missing_version_marks_failed(env, monkeypatch):
    """A run whose DocumentVersion is missing is marked failed with INVALID_FILE."""
    store = env
    run_id = _seed_run(store, run_id="run_qc_nover", doc_id="doc_qc_nover", source_bytes=b"%PDF-1.4 fake")

    # Delete the DocumentVersion to simulate a missing version
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        session.query(DocumentVersion).filter(DocumentVersion.id == run.document_version_id).delete()

    payload = build_envelope("document.process.requested", run_id)
    result = qc_module.handle_payload(store, payload)

    assert result is True
    status, error_code, _ = _run_status(run_id)
    assert status == "failed"
    assert error_code == "INVALID_FILE"

    snap = get_worker_metrics().snapshot()["counters"]
    assert snap["jobs_started"] == 1
    assert snap["jobs_failed"] == 1


def test_consume_multiple_envelopes(env, monkeypatch):
    """Publish multiple envelopes, consume all, assert all runs succeeded."""
    store = env
    run_ids = []
    for i in range(3):
        rid = _seed_run(store, run_id=f"run_qc_multi_{i}", doc_id=f"doc_qc_multi_{i}", source_bytes=b"%PDF-1.4 fake")
        run_ids.append(rid)

    def fake_run_pipeline(*args, **kwargs):
        return _FakePipelineResult(pages=1)

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    q: QueueProtocol = InMemoryQueue()
    for rid in run_ids:
        payload = build_envelope("document.process.requested", rid)
        q.publish("opendoc.jobs", payload)

    assert q.depth("opendoc.jobs") == 3

    results = []
    q.consume("opendoc.jobs", lambda p: results.append(qc_module.handle_payload(store, p)), max_messages=3)

    assert len(results) == 3
    assert all(r is True for r in results)

    for rid in run_ids:
        status, _, _ = _run_status(rid)
        assert status == "succeeded"

    snap = get_worker_metrics().snapshot()["counters"]
    assert snap["jobs_started"] == 3
    assert snap["jobs_succeeded"] == 3
    assert snap["jobs_failed"] == 0


def test_handle_payload_vietnamese_diacritics_preserved(env, monkeypatch):
    """Unicode (Vietnamese diacritics) in the envelope survives the round-trip."""
    store = env
    run_id = _seed_run(store, run_id="run_qc_vi", doc_id="doc_qc_vi", source_bytes=b"%PDF-1.4 fake")

    def fake_run_pipeline(*args, **kwargs):
        return _FakePipelineResult(pages=1)

    monkeypatch.setattr(qc_module, "run_pipeline", fake_run_pipeline)

    q: QueueProtocol = InMemoryQueue()
    payload = build_envelope(
        "document.process.requested",
        run_id,
        note="Tiến độ OCR",
    )
    q.publish("opendoc.jobs", payload)

    seen = []
    q.consume("opendoc.jobs", lambda p: seen.append(p), max_messages=1)

    assert len(seen) == 1
    assert seen[0]["note"] == "Tiến độ OCR"
    assert seen[0]["processing_run_id"] == run_id

    # Now process it
    result = qc_module.handle_payload(store, seen[0])
    assert result is True
    status, _, _ = _run_status(run_id)
    assert status == "succeeded"
