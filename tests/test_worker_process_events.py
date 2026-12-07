"""§9.4 worker→API event observability (log_event contract).

Asserts ``workers/worker.py`` emits ``document.process.failed`` (and
``document.process.succeeded`` / ``document.process.progress``) through
structured ``log_event`` so the event contract is greppable in logs even
when no RabbitMQ broker is configured (DB-queue MVP).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import worker as worker_module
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
    worker_module._failure_counts.clear()
    worker_module._event_publisher = None

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    worker_module._event_publisher = None
    worker_module._failure_counts.clear()
    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _seed_run(store: LocalObjectStore, *, run_id: str, doc_id: str) -> str:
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
                file_size_bytes=14,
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


def _events_from_caplog(caplog) -> list[dict]:
    out = []
    for record in caplog.records:
        fields = getattr(record, "_opendoc_fields", None)
        if not isinstance(fields, dict):
            continue
        event = fields.get("event")
        if isinstance(event, str) and event.startswith("document.process."):
            payload = {"event": event}
            payload.update(fields.get("fields") or {})
            out.append(payload)
    return out


def test_failure_path_emits_document_process_failed(env, monkeypatch, caplog):
    """Pipeline crash must emit document.process.failed via log_event."""
    store = env
    run_id = _seed_run(store, run_id="run_evt_fail", doc_id="doc_evt_fail")

    def fake_run_pipeline(*args, **kwargs):
        raise RuntimeError("simulated pipeline crash")

    monkeypatch.setattr(worker_module, "run_pipeline", fake_run_pipeline)
    caplog.set_level(logging.INFO, logger=worker_module._logger.name)

    assert worker_module.process_one(store) is True

    events = _events_from_caplog(caplog)
    names = [e["event"] for e in events]
    assert "document.process.failed" in names, (
        f"log_event never received document.process.failed; got {names}"
    )
    failed = next(e for e in events if e["event"] == "document.process.failed")
    assert failed.get("processing_run_id") == run_id
    assert failed.get("error_code") == "INTERNAL_ERROR"
    assert "retryable" in failed
    assert "attempt" in failed
    # Progress is also emitted at claim.
    assert "document.process.progress" in names


def test_success_path_emits_document_process_succeeded(env, monkeypatch, caplog):
    """Successful pipeline must emit document.process.succeeded with artifact_keys."""
    store = env
    run_id = _seed_run(store, run_id="run_evt_ok", doc_id="doc_evt_ok")

    def fake_run_pipeline(*args, **kwargs):
        from tests.test_worker_queue_contract import _FakePipelineResult

        return _FakePipelineResult(pages=1)

    monkeypatch.setattr(worker_module, "run_pipeline", fake_run_pipeline)
    caplog.set_level(logging.INFO, logger=worker_module._logger.name)

    assert worker_module.process_one(store) is True

    events = _events_from_caplog(caplog)
    names = [e["event"] for e in events]
    assert "document.process.succeeded" in names, (
        f"log_event never received document.process.succeeded; got {names}"
    )
    ok = next(e for e in events if e["event"] == "document.process.succeeded")
    assert ok.get("processing_run_id") == run_id
    assert isinstance(ok.get("artifact_keys"), dict)
    assert "canonical_document" in ok["artifact_keys"]


def test_publish_hook_receives_failed_envelope(env, monkeypatch):
    """When a publish hook is installed, document.process.failed is published too."""
    store = env
    run_id = _seed_run(store, run_id="run_evt_pub", doc_id="doc_evt_pub")

    def fake_run_pipeline(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "run_pipeline", fake_run_pipeline)

    published: list[dict] = []
    worker_module._event_publisher = published.append

    assert worker_module.process_one(store) is True

    failed = [p for p in published if p.get("event_type") == "document.process.failed"]
    assert failed, f"publish hook never saw document.process.failed: {published}"
    assert failed[0]["processing_run_id"] == run_id
    assert failed[0]["schema_version"] == "1.0"
    # envelope required fields
    assert "event_id" in failed[0]
    assert failed[0]["idempotency_key"] == run_id
