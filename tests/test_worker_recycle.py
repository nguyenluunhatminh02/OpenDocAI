"""Worker recycle / poison-map regressions (Master Plan §17.3).

Covers:
- Poison map keys are exactly ``(processing_run_id, sha256)`` — failures are
  counted per run+content pair, not per document alone.
- A successful run clears its failure count from the map.
- ``process_one`` returns True exactly once per call after a failure (one job
  per call, no internal spin).
- With ``run_pipeline`` left untouched, the worker executes the pipeline via
  the sandbox child (spy on ``run_with_limits`` receiving ``_pipeline_child``).

All tests monkeypatch ``run_with_limits`` so no real process is spawned; the
suite stays well under 20s.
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
    worker_module._failure_counts.clear()


def _ingest(store: LocalObjectStore, name: str) -> tuple[str, str, str]:
    """Seed workspace/document/version/run; returns (run_id, doc_id, sha256)."""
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
        return run.id, doc.id, sha


def _sha_of(run_id: str) -> str:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        version = session.get(DocumentVersion, run.document_version_id)
        return version.sha256


def _status(run_id: str) -> str:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status


def _fail_sandbox(func, *args, **kwargs):
    return (False, "RuntimeError: deterministic pipeline crash\n...")


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult that worker logic accepts."""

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


class TestPoisonMapKeyShape:
    def test_failure_key_is_processing_run_and_sha256(self, env, monkeypatch):
        """One failure is recorded under exactly (processing_run_id, sha256)."""
        store = env
        run_id, _doc_id, sha = _ingest(store, "simple.pdf")
        monkeypatch.setattr(worker_module, "run_with_limits", _fail_sandbox)

        assert worker_module.process_one(store) is True

        assert worker_module._failure_counts == {(run_id, sha): 1}
        key = next(iter(worker_module._failure_counts))
        assert isinstance(key, tuple)
        assert len(key) == 2
        assert all(isinstance(part, str) for part in key)
        assert key[0] == run_id
        assert key[1] == sha
        # The sha in the key is the version's content hash, not the doc id.
        assert key[1] == _sha_of(run_id)
        assert key[1] != _doc_id

    def test_same_content_different_runs_get_separate_keys(self, env, monkeypatch):
        """Failures are counted per (run, sha) pair, not per sha alone."""
        store = env
        run1, _doc1, sha1 = _ingest(store, "simple.pdf")
        run2, _doc2, sha2 = _ingest(store, "simple.pdf")
        assert sha1 == sha2  # identical content
        assert run1 != run2
        monkeypatch.setattr(worker_module, "run_with_limits", _fail_sandbox)

        # First call fails run1 once (claim order is created_at asc).
        assert worker_module.process_one(store) is True
        assert worker_module._failure_counts == {(run1, sha1): 1}

        # A requeued run is claimed oldest-first and would starve run2; make
        # run1 terminal so the next claim serves run2.
        with get_session() as session:
            session.get(ProcessingRun, run1).status = "failed"

        # Second call fails run2 once — a distinct key for identical content.
        assert worker_module.process_one(store) is True
        assert worker_module._failure_counts == {(run1, sha1): 1, (run2, sha2): 1}


class TestSuccessClearsFailureCount:
    def test_successful_run_clears_its_failure_count(self, env, monkeypatch):
        store = env
        run_id, _doc_id, sha = _ingest(store, "simple.pdf")

        calls = {"n": 0}

        def fake(func, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return (False, "RuntimeError: transient")
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake)

        # First attempt fails: failure count is recorded under the key.
        assert worker_module.process_one(store) is True
        assert worker_module._failure_counts == {(run_id, sha): 1}

        # Second attempt succeeds: the key is popped from the map.
        assert worker_module.process_one(store) is True
        assert (run_id, sha) not in worker_module._failure_counts
        assert worker_module._failure_counts == {}
        assert _status(run_id) == "succeeded"


class TestProcessOneNoSpin:
    def test_returns_true_once_per_call_after_failure(self, env, monkeypatch):
        """Each process_one call handles exactly one job and returns True.

        After a failure the run is requeued; the next call claims it once —
        process_one must not drain the queue internally (no spin) and must not
        return False while work remains (no idle-spin either).
        """
        store = env
        run1, _doc1, _sha1 = _ingest(store, "simple.pdf")
        run2, _doc2, _sha2 = _ingest(store, "simple.pdf")
        get_worker_metrics().reset()

        calls = {"n": 0}

        def fake(func, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return (False, "RuntimeError: boom")
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake)

        # Call 1: exactly one job (run1 fails and is requeued); run2 untouched.
        assert worker_module.process_one(store) is True
        assert calls["n"] == 1
        assert _status(run1) == "queued"
        assert _status(run2) == "queued"

        # Call 2: exactly one more job (run1 retried, succeeds); run2 still queued.
        assert worker_module.process_one(store) is True
        assert calls["n"] == 2
        assert _status(run1) == "succeeded"
        assert _status(run2) == "queued"

        # Call 3: run2 is served; still one job per call.
        assert worker_module.process_one(store) is True
        assert calls["n"] == 3
        assert _status(run2) == "succeeded"

        # Empty queue: False (run_forever sleeps instead of spinning).
        assert worker_module.process_one(store) is False

        snap = get_worker_metrics().snapshot()["counters"]
        assert snap["jobs_started"] == 3
        assert snap["jobs_failed"] == 1
        assert snap["jobs_succeeded"] == 2


class TestSandboxChildExecution:
    def test_run_pipeline_goes_through_sandbox_child(self, env, monkeypatch):
        """With run_pipeline untouched, the job runs in the sandbox child.

        ``process_one`` must call ``run_with_limits`` with the module-level
        ``_pipeline_child`` entry point (spawn-picklable), never the in-process
        ``run_pipeline`` seam (that path is only for monkeypatched tests).
        """
        store = env
        run_id, doc_id, _sha = _ingest(store, "simple.pdf")

        # Sanity: the in-process seam is untouched (production path).
        assert worker_module.run_pipeline is worker_module._ORIGINAL_RUN_PIPELINE
        # The sandbox hook is available to spy on.
        assert callable(worker_module.run_with_limits)

        spy: dict[str, object] = {}

        def spy_run_with_limits(func, *args, **kwargs):
            spy["func"] = func
            spy["args"] = args
            spy["kwargs"] = kwargs
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", spy_run_with_limits)

        assert worker_module.process_one(store) is True

        # The sandbox child entry point was used — not the in-process seam.
        assert spy["func"] is worker_module._pipeline_child
        assert spy["func"] is not worker_module.run_pipeline
        # Source path is the job-local copy inside the tempdir.
        source_arg = spy["args"][0]
        assert isinstance(source_arg, str)
        assert Path(source_arg).name.startswith("source")
        assert Path(source_arg).parent.name.startswith("opendoc_job_")

        kwargs = spy["kwargs"]
        assert kwargs["processing_run_id"] == run_id
        assert kwargs["document_id"] == doc_id
        # Per-job sandbox limits are forwarded.
        assert kwargs["timeout_s"] == 5.0
        assert kwargs["max_memory_mb"] == 256
        assert kwargs["max_cpu_seconds"] == 5
        assert kwargs["tmpdir"] is not None

        assert _status(run_id) == "succeeded"
        assert worker_module._failure_counts == {}
