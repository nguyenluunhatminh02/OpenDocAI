"""Tests for worker error-code taxonomy mapping and permanent-code no-retry.

Covers:
- ``classify_job_error`` maps known exceptions to §19.4 taxonomy codes
  (not raw class names like ``RUNTIMEERROR`` / ``VALUEERROR``).
- ``SandboxError`` codes flow through unchanged.
- Unknown exceptions fall back to ``INTERNAL_ERROR``.
- Permanent error codes (INVALID_FILE, PASSWORD_PROTECTED, UNSUPPORTED_FORMAT,
  PAGE_LIMIT_EXCEEDED) cause immediate ``status=failed`` without requeue,
  even when attempts remain.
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
from opendoc_ai.ingestion.validate import ValidationError
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import queue_consumer as qc_module
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics
from opendoc_ai.workers.worker import SandboxError

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "5")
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


def _ingest(store: LocalObjectStore, name: str = "simple.pdf"):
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
            status="processing",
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


def _run_status(run_id: str):
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status, run.error_code, run.attempt


# ---------------------------------------------------------------------------
# classify_job_error mapping
# ---------------------------------------------------------------------------


class TestClassifyJobError:
    def test_sandbox_error_code_passes_through(self):
        err = SandboxError("TIMEOUT: exceeded 5s", "PARSER_TIMEOUT")
        assert worker_module.classify_job_error(err) == "PARSER_TIMEOUT"

    def test_sandbox_error_resource_limit(self):
        err = SandboxError("KILLED: signal 9", "RESOURCE_LIMIT_EXCEEDED")
        assert worker_module.classify_job_error(err) == "RESOURCE_LIMIT_EXCEEDED"

    def test_validation_error_maps_to_invalid_file(self):
        err = ValidationError("INVALID_FILE", "File is empty.")
        assert worker_module.classify_job_error(err) == "INVALID_FILE"

    def test_validation_error_password_protected(self):
        err = ValidationError("PASSWORD_PROTECTED", "Encrypted PDF.")
        assert worker_module.classify_job_error(err) == "PASSWORD_PROTECTED"

    def test_validation_error_unsupported_format(self):
        err = ValidationError("UNSUPPORTED_FORMAT", "Bad mime.")
        assert worker_module.classify_job_error(err) == "UNSUPPORTED_FORMAT"

    def test_validation_error_page_limit(self):
        err = ValidationError("PAGE_LIMIT_EXCEEDED", "Too many pages.")
        assert worker_module.classify_job_error(err) == "PAGE_LIMIT_EXCEEDED"

    def test_unknown_exception_falls_back_to_internal_error(self):
        assert worker_module.classify_job_error(RuntimeError("boom")) == "INTERNAL_ERROR"
        assert worker_module.classify_job_error(ValueError("nope")) == "INTERNAL_ERROR"
        assert worker_module.classify_job_error(Exception("x")) == "INTERNAL_ERROR"

    def test_does_not_produce_raw_class_names(self):
        """The old bug produced RUNTIMEERROR / VALUEERROR. Must never happen."""
        code = worker_module.classify_job_error(RuntimeError("x"))
        assert code != "RUNTIMEERROR"
        assert code != "VALUEERROR"
        assert code in worker_module.ERROR_CODES if hasattr(worker_module, "ERROR_CODES") else True
        from opendoc_ai.observability.errors import is_valid_error_code
        assert is_valid_error_code(code)

    def test_queue_consumer_classify_job_error_matches(self):
        """queue_consumer.classify_job_error must agree with worker's."""
        err = SandboxError("TIMEOUT: 5s", "PARSER_TIMEOUT")
        assert qc_module.classify_job_error(err) == "PARSER_TIMEOUT"
        assert qc_module.classify_job_error(RuntimeError("x")) == "INTERNAL_ERROR"
        ve = ValidationError("PASSWORD_PROTECTED", "encrypted")
        assert qc_module.classify_job_error(ve) == "PASSWORD_PROTECTED"


# ---------------------------------------------------------------------------
# Permanent codes: no retry
# ---------------------------------------------------------------------------


class TestPermanentErrorCodesNoRetry:
    """Permanent error codes must cause immediate failure, never requeue."""

    @pytest.mark.parametrize("code", sorted(worker_module.PERMANENT_ERROR_CODES))
    def test_permanent_code_fails_immediately_worker(self, env, monkeypatch, code):
        """worker.process_one: a permanent error code -> status=failed on first attempt."""
        store = env
        run_id, doc_id = _ingest(store)

        def boom(*args, **kwargs):
            raise ValidationError(code, f"simulated {code}")

        monkeypatch.setattr(worker_module, "run_pipeline", boom)

        assert worker_module.process_one(store) is True
        status, error_code, attempt = _run_status(run_id)
        assert status == "failed", f"Expected failed for {code}, got {status}"
        assert error_code == code
        # attempt was incremented to 1 by claim_next_run; must NOT be requeued.
        assert attempt == 1

    def test_non_permanent_error_still_retries(self, env, monkeypatch):
        """A non-permanent error (INTERNAL_ERROR) must still requeue."""
        store = env
        run_id, _ = _ingest(store)

        def boom(*args, **kwargs):
            raise RuntimeError("transient failure")

        monkeypatch.setattr(worker_module, "run_pipeline", boom)

        assert worker_module.process_one(store) is True
        status, error_code, attempt = _run_status(run_id)
        assert status == "queued"
        assert error_code == "INTERNAL_ERROR"
        assert attempt == 1

    @pytest.mark.parametrize("code", sorted(worker_module.PERMANENT_ERROR_CODES))
    def test_permanent_code_fails_immediately_queue_consumer(self, env, monkeypatch, code):
        """queue_consumer.handle_payload: permanent error -> status=failed immediately."""
        store = env
        run_id = f"run_perm_{code}"
        doc_id = f"doc_perm_{code}"
        source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
        store.put(source_key, b"%PDF-1.4 fake", content_type="application/pdf")

        with get_session() as session:
            ws = ensure_workspace(session)
            session.add(Document(
                id=doc_id, workspace_id=ws.id, display_name=f"{doc_id}.pdf",
                mime_type="application/pdf", file_size_bytes=13,
                sha256="0" * 64, status="processing",
            ))
            session.add(DocumentVersion(
                id=f"dv_{doc_id}", document_id=doc_id, version_number=1,
                source_object_key=source_key, sha256="0" * 64, page_count=1,
            ))
            session.add(ProcessingRun(
                id=run_id, document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id, pipeline_profile="balanced-v1",
                engine_name="pipeline", engine_version="0.1.0",
                status="queued", attempt=0, total_pages=1,
            ))

        def boom(*args, **kwargs):
            raise ValidationError(code, f"simulated {code}")

        monkeypatch.setattr(qc_module, "run_pipeline", boom)

        assert qc_module.handle_payload(store, {"processing_run_id": run_id}) is True
        with get_session() as session:
            run = session.get(ProcessingRun, run_id)
            assert run.status == "failed"
            assert run.error_code == code
            # attempt was incremented to 1 by handle_payload; must NOT be requeued.
            assert run.attempt == 1
