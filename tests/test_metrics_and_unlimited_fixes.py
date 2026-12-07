"""Tests for metrics honesty fixes and zero-means-unlimited behavior.

Covers:
- ``quota.check_rate``: ``OPENDOC_RATE_LIMIT_RPM=0`` means unlimited (matches
  ``.env.example``: "Empty/0 = unlimited"); previously ``0`` blocked every
  request because ``len(bucket) >= 0`` was always true.
- ``quota.enforce_quota``: ``OPENDOC_QUOTA_BYTES_PER_WORKSPACE=0`` means
  unlimited; previously ``0`` blocked every upload (``used + incoming > 0``).
- ``workers/worker.py`` job outcome paths update the shared API
  ``MetricsRegistry`` so ``opendoc_jobs_succeeded_total`` /
  ``opendoc_jobs_failed_total`` are no longer test-only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.api.metrics import get_metrics_registry
from opendoc_ai.api.quota import (
    QuotaExceeded,
    check_rate,
    enforce_quota,
    reset_rate_state,
)
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun, Workspace
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Isolated DB + object store + settings for each test."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_RPM", raising=False)

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()
    get_worker_metrics().reset()
    get_metrics_registry().reset()
    reset_rate_state()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_state()
    get_metrics_registry().reset()


def _ingest(store: LocalObjectStore, name: str = "simple.pdf") -> tuple[str, str]:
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
        return run.id, doc.id


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult accepted by worker logic."""

    def __init__(self, *, pages: int = 1) -> None:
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
                    applied_rotation_deg=0.0,
                    skew_angle_deg=0.0,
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
# rpm=0 → unlimited
# ---------------------------------------------------------------------------


class TestRateLimitZeroIsUnlimited:
    def test_check_rate_zero_allows_all_requests(self, env, monkeypatch):
        """OPENDOC_RATE_LIMIT_RPM=0 must allow every request (unlimited)."""
        monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "0")
        config.get_settings.cache_clear()

        for _ in range(100):
            assert check_rate("ws-zero-rpm") is True

    def test_check_rate_zero_does_not_record_hits(self, env, monkeypatch):
        """The unlimited short-circuit must not populate the bucket."""
        monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "0")
        config.get_settings.cache_clear()

        assert check_rate("ws-zero-no-record", now=1000.0) is True
        assert check_rate("ws-zero-no-record", now=1001.0) is True
        # No hits recorded → switching to a limit of 1 starts a fresh window.
        monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "1")
        config.get_settings.cache_clear()
        assert check_rate("ws-zero-no-record", now=1002.0) is True
        assert check_rate("ws-zero-no-record", now=1003.0) is False

    def test_check_rate_positive_limit_still_enforced(self, env, monkeypatch):
        """Sanity: a positive limit must still deny the overflow request."""
        monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "2")
        config.get_settings.cache_clear()

        assert check_rate("ws-nonzero") is True
        assert check_rate("ws-nonzero") is True
        assert check_rate("ws-nonzero") is False


# ---------------------------------------------------------------------------
# quota=0 → unlimited
# ---------------------------------------------------------------------------


class TestQuotaZeroIsUnlimited:
    def test_enforce_quota_zero_allows_upload(self, env):
        """OPENDOC_QUOTA_BYTES_PER_WORKSPACE=0 must allow any upload."""
        monkeypatch = pytest.MonkeyPatch()
        try:
            monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "0")
            config.get_settings.cache_clear()

            with get_session() as session:
                ws = ensure_workspace(session, "ws-zero-quota")
                # Existing usage plus a huge incoming upload must not raise.
                session.add(
                    Document(
                        workspace_id=ws.id,
                        display_name="existing.pdf",
                        mime_type="application/pdf",
                        file_size_bytes=10_000,
                        sha256="b" * 64,
                        status="uploaded",
                    )
                )
                session.flush()
                enforce_quota(session, ws.id, 10**12)  # must not raise
        finally:
            monkeypatch.undo()
            config.get_settings.cache_clear()

    def test_enforce_quota_zero_allows_upload_via_api_helper(self, env, monkeypatch):
        """``app._enforce_upload_quota`` path: quota=0 must return None (allow)."""
        from opendoc_ai.api.app import _enforce_upload_quota

        monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "0")
        config.get_settings.cache_clear()

        with get_session() as session:
            result = _enforce_upload_quota(session, "default", 10**9, "req_zero")
        assert result is None  # None → request proceeds (unlimited)

    def test_enforce_quota_positive_still_raises(self, env, monkeypatch):
        """Sanity: a positive quota must still raise QuotaExceeded."""
        monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
        config.get_settings.cache_clear()

        with get_session() as session:
            ws = ensure_workspace(session, "ws-positive-quota")
            with pytest.raises(QuotaExceeded):
                enforce_quota(session, ws.id, 5000)


# ---------------------------------------------------------------------------
# worker.py → shared API MetricsRegistry (opendoc_jobs_*)
# ---------------------------------------------------------------------------


class TestWorkerUpdatesApiJobCounters:
    def test_success_increments_jobs_succeeded(self, env, monkeypatch):
        """A successful process_one run must bump opendoc_jobs_succeeded_total."""
        store = env
        _ingest(store)

        def fake_run_with_limits(func, *args, **kwargs):
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        assert worker_module.process_one(store) is True

        snap = get_metrics_registry().snapshot()
        assert snap["jobs_succeeded"] == 1
        assert snap["jobs_failed"] == 0

    def test_failure_increments_jobs_failed(self, env, monkeypatch):
        """A failed process_one run must bump opendoc_jobs_failed_total."""
        store = env
        _ingest(store)

        def fake_run_with_limits(func, *args, **kwargs):
            return (False, "KILLED: signal 9 (simulated OOM)")

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)

        assert worker_module.process_one(store) is True

        snap = get_metrics_registry().snapshot()
        assert snap["jobs_failed"] == 1
        assert snap["jobs_succeeded"] == 0

    def test_missing_version_increments_jobs_failed(self, env):
        """The version-missing early-exit path must also record a failure."""
        store = env
        with get_session() as session:
            ws = session.query(Workspace).filter(Workspace.name == "default").one()
            doc = Document(
                workspace_id=ws.id,
                display_name="orphan.pdf",
                mime_type="application/pdf",
                file_size_bytes=10,
                sha256="c" * 64,
                status="uploaded",
            )
            session.add(doc)
            session.flush()
            # DocumentVersion row deliberately missing for this run.
            run = ProcessingRun(
                document_version_id="missing-version-id",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="queued",
            )
            session.add(run)

        assert worker_module.process_one(store) is True

        snap = get_metrics_registry().snapshot()
        assert snap["jobs_failed"] == 1

    def test_worker_metrics_and_api_registry_both_updated(self, env, monkeypatch):
        """Both registries (worker in-process + shared API) stay in sync."""
        store = env
        _ingest(store)

        def fake_run_with_limits(func, *args, **kwargs):
            return (True, _FakePipelineResult())

        monkeypatch.setattr(worker_module, "run_with_limits", fake_run_with_limits)
        assert worker_module.process_one(store) is True

        worker_snap = get_worker_metrics().snapshot()["counters"]
        api_snap = get_metrics_registry().snapshot()
        assert worker_snap["jobs_succeeded"] == 1
        assert api_snap["jobs_succeeded"] == 1
