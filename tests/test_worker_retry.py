"""Regression tests for worker isolation (Master Plan §17.3).

Covers:
- Worker survives a simulated PDF crash / OOM inside the sandbox and
  continues to serve the next job.
- Poison detection: repeated failures on the same
  ``(processing_run_id, sha256)`` stop reparse and mark the run failed
  with ``POISON_MESSAGE``.
- WorkerMetrics counters are updated by the worker loop.
- Sandbox classification maps TIMEOUT / CPU_LIMIT / KILLED to
  ``RESOURCE_LIMIT_EXCEEDED`` or ``SANDBOX_TIMEOUT``.

The real sandbox spawns a child process per call (heavy). Most tests
monkeypatch ``run_with_limits`` to inject deterministic outcomes so the
suite stays fast and cross-platform. One integration test exercises the
real sandbox with a tiny crash function.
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
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "2")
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


def _ingest(store: LocalObjectStore, name: str, *, workspace_name: str = "default"):
    data = (FIXTURES / name).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = f"sources/{name}"
    store.put(key, data, content_type="application/pdf")

    with get_session() as session:
        ws = session.query(Workspace).filter(Workspace.name == workspace_name).one()
        doc = Document(
            workspace_id=ws.id,
            display_name=name,
            mime_type="application/pdf",
            file_size_bytes=len(data),
            sha256=sha,
            status="uploaded",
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


def _run_status(run_id: str) -> tuple[str, str | None, str | None]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status, run.error_code, run.error_message_safe


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult that worker logic accepts.

    Uses a module-level class so it is picklable if a future test forwards it
    through the real sandbox queue.
    """

    def __init__(self, *, pages: int = 1):
        from datetime import datetime, timezone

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


class TestWorkerSurvivesSandboxFailures:
    def test_crash_then_success(self, env, monkeypatch):
        """A simulated OOM/crash on job 1 must not prevent job 2 from succeeding."""
        store = env
        run1, _ = _ingest(store, "simple.pdf")
        run2, _ = _ingest(store, "simple.pdf")

        calls = {"n": 0}

        def fake_run_with_limits(func, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return (False, "KILLED: signal 9 (simulated OOM)")
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        assert worker_module.process_one(store) is True
        s1, code1, _ = _run_status(run1)
        assert s1 == "queued"
        assert code1 == "RESOURCE_LIMIT_EXCEEDED"

        # Worker is alive: the requeued run1 is retried and the other job
        # run2 is served afterwards (claim order is created_at asc).
        assert worker_module.process_one(store) is True
        assert worker_module.process_one(store) is True
        assert _run_status(run1)[0] == "succeeded"
        assert _run_status(run2)[0] == "succeeded"

        snap = get_worker_metrics().snapshot()["counters"]
        assert snap["jobs_started"] == 3
        assert snap["jobs_failed"] == 1
        assert snap["jobs_succeeded"] == 2

    def test_timeout_is_retried_within_max_attempts(self, env, monkeypatch):
        store = env
        run_id, _ = _ingest(store, "simple.pdf")

        def fake_run_with_limits(func, *args, **kwargs):
            return (False, "TIMEOUT: exceeded 5s")

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        worker_module.process_one(store)
        s, code, _ = _run_status(run_id)
        assert s == "queued"
        assert code == "SANDBOX_TIMEOUT"


class TestPoisonDetection:
    def test_repeated_failures_mark_poison(self, env, monkeypatch):
        store = env
        run_id, _ = _ingest(store, "simple.pdf")

        def fake_run_with_limits(func, *args, **kwargs):
            return (False, "RuntimeError: deterministic pipeline crash\n...")

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        worker_module.process_one(store)
        s1, code1, _ = _run_status(run_id)
        assert s1 == "queued"

        worker_module.process_one(store)
        s2, code2, msg2 = _run_status(run_id)
        assert s2 == "failed"
        assert code2 == "POISON_MESSAGE"
        assert msg2 and "reparse stopped" in msg2.lower()

    def test_success_resets_poison_counter(self, env, monkeypatch):
        store = env
        run_id, _ = _ingest(store, "simple.pdf")
        sha = None
        with get_session() as session:
            run = session.get(ProcessingRun, run_id)
            v = session.get(DocumentVersion, run.document_version_id)
            sha = v.sha256

        calls = {"n": 0}

        def fake_run_with_limits(func, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return (False, "RuntimeError: transient")
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        worker_module.process_one(store)
        assert (run_id, sha) in worker_module._failure_counts
        worker_module.process_one(store)
        assert (run_id, sha) not in worker_module._failure_counts
        s, _, _ = _run_status(run_id)
        assert s == "succeeded"


class TestWorkerMetricsWiring:
    def test_metrics_recorded_on_success(self, env, monkeypatch):
        store = env
        _ingest(store, "simple.pdf")

        def fake_run_with_limits(func, *args, **kwargs):
            return (True, _FakePipelineResult(pages=3))

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)
        worker_module.process_one(store)
        snap = get_worker_metrics().snapshot()
        assert snap["counters"]["jobs_started"] == 1
        assert snap["counters"]["jobs_succeeded"] == 1
        assert snap["counters"]["pages_processed"] == 3
        assert snap["durations"]["stages"]["pipeline"]["count"] == 1
        assert snap["durations"]["stages"]["job"]["count"] == 1


class TestSandboxClassification:
    def test_classify_sandbox_error_branches(self):
        assert worker_module._classify_sandbox_error("TIMEOUT: exceeded 5s") == "SANDBOX_TIMEOUT"
        assert worker_module._classify_sandbox_error("CPU_LIMIT: exceeded 5s") == "RESOURCE_LIMIT_EXCEEDED"
        assert worker_module._classify_sandbox_error("KILLED: signal 9") == "RESOURCE_LIMIT_EXCEEDED"
        assert worker_module._classify_sandbox_error("MemoryError: oom") == "RESOURCE_LIMIT_EXCEEDED"
        assert worker_module._classify_sandbox_error("RuntimeError: boom") == "PIPELINE_ERROR"


def _crash_child():
    """Module-level: must be picklable by the spawn-based sandbox."""
    raise RuntimeError("simulated PDF parser crash")


def _ok_child():
    """Module-level: must be picklable by the spawn-based sandbox."""
    return "alive"


class TestRealSandboxRegression:
    def test_child_crash_does_not_kill_worker(self):
        from opendoc_ai.security.sandbox import run_with_limits

        ok, err = run_with_limits(_crash_child, timeout_s=10.0, max_memory_mb=512)
        assert ok is False
        assert "RuntimeError" in err

        ok2, result = run_with_limits(_ok_child, timeout_s=10.0)
        assert ok2 is True
        assert result == "alive"


class TestRealSandboxWorkerRegression:
    """§17.3 regression: a crashing PDF job must not take the worker down;
    subsequent jobs are served by fresh child processes (real sandbox)."""

    def test_crash_job_then_real_jobs_succeed(self, env, monkeypatch):
        store = env
        # The child process inherits the process env: raise limits so heavy
        # library imports inside the real sandbox do not trip the caps.
        monkeypatch.setenv("OPENDOC_WORKER_MAX_MEMORY_MB", "4096")
        monkeypatch.setenv("OPENDOC_WORKER_TIMEOUT_SECONDS", "60")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_CPU_SECONDS", "60")
        run1, _ = _ingest(store, "simple.pdf")
        run2, _ = _ingest(store, "simple.pdf")

        from opendoc_ai.security.sandbox import run_with_limits as real_sandbox

        calls = {"n": 0}

        def sandbox_wrapper(func, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return real_sandbox(_crash_child, timeout_s=15.0, max_memory_mb=512)
            return real_sandbox(func, *args, **kwargs)

        monkeypatch.setattr(worker_module, "run_with_limits", sandbox_wrapper)

        assert worker_module.process_one(store) is True
        status1, code1, _ = _run_status(run1)
        assert status1 == "queued"
        assert code1 == "PIPELINE_ERROR"

        assert worker_module.process_one(store) is True
        assert _run_status(run1)[0] in ("succeeded", "review_required")
        assert worker_module.process_one(store) is True
        assert _run_status(run2)[0] in ("succeeded", "review_required")
