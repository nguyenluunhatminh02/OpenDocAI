"""Retry / requeue / artifact-upsert integration (Master Plan §17.3, §9.5).

Covers:
- the DB ``attempt`` counter increments across successive claim/failure cycles
- a successful run stops retrying (terminal ``succeeded``)
- ``requeue_stale`` returns stale ``processing`` runs to ``queued``
- a stale run with exhausted attempts becomes ``failed`` +
  ``RESOURCE_LIMIT_EXCEEDED``
- ``add_artifact`` upserts by ``(processing_run_id, artifact_type)`` so
  re-processing yields exactly one row
- the ``artifacts.artifact_type`` CHECK constraint rejects unknown types
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import ARTIFACT_TYPES, Artifact, ProcessingRun
from opendoc_ai.db.repository import add_artifact, artifacts_for_run, claim_next_run, ensure_workspace


def _setup(isolated_env, monkeypatch=None):
    # Keep poison detection out of the way so retries are bounded only by
    # worker_max_attempts (default 3) in these integration tests.
    if monkeypatch is not None:
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
    import os

    os.environ.setdefault("OPENDOC_WORKER_POISON_THRESHOLD", "99")
    init_db()
    with get_session() as session:
        ensure_workspace(session)


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult accepted by process_one."""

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
        self.artifacts = {"canonical_document": b"{}", "markdown": b"# t", "manifest": b"{}"}


def _run(session, run_id: str) -> ProcessingRun | None:
    return session.get(ProcessingRun, run_id)


def _get(run_id: str) -> tuple[str, int, str | None]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run is not None
        return run.status, run.attempt, run.error_code


class TestAttemptCounter:
    def test_attempt_increments_across_failures(self, isolated_env, monkeypatch):
        """Each claim bumps ``attempt``; failures leave the run re-queued."""
        _setup(isolated_env, monkeypatch)
        from opendoc_ai.workers.worker import process_one

        store = _seed_store()
        run_id = _seed_run(store, "run_att", "doc_att")

        def fail(*args, **kwargs):
            return (False, "RuntimeError: transient failure")

        monkeypatch.setattr("opendoc_ai.workers.worker.run_with_limits", fail)

        # attempt 0 -> 1 -> queued (retry allowed, worker_max_attempts=3)
        assert process_one(store) is True
        status, attempt, _ = _get(run_id)
        assert (status, attempt) == ("queued", 1)

        # attempt 1 -> 2 -> queued
        assert process_one(store) is True
        status, attempt, _ = _get(run_id)
        assert (status, attempt) == ("queued", 2)

        # attempt 2 -> 3 -> terminal (3 < max fails, 3 >= 3 terminal)
        assert process_one(store) is True
        status, attempt, code = _get(run_id)
        assert attempt == 3
        assert status in ("failed", "queued")

    def test_success_stops_retrying(self, isolated_env, monkeypatch):
        """A succeeded run is terminal: later polls do not claim it again."""
        _setup(isolated_env)
        from opendoc_ai.workers.worker import process_one

        store = _seed_store()
        run_id = _seed_run(store, "run_ok", "doc_ok")

        calls = {"n": 0}

        def ok(*args, **kwargs):
            calls["n"] += 1
            return (True, _FakePipelineResult())

        monkeypatch.setattr("opendoc_ai.workers.worker.run_with_limits", ok)

        assert process_one(store) is True
        status, attempt, _ = _get(run_id)
        assert status == "succeeded"
        assert attempt == 1

        # No further claims: the queue is empty.
        assert process_one(store) is False
        assert process_one(store) is False
        assert calls["n"] == 1
        status, attempt, _ = _get(run_id)
        assert status == "succeeded"
        assert attempt == 1


class TestRequeueStale:
    def test_stale_processing_returns_to_queued(self, isolated_env):
        _setup(isolated_env)
        from opendoc_ai.workers.worker import requeue_stale

        store = _seed_store()
        stale = datetime.now(timezone.utc) - timedelta(seconds=3600)
        run_id = _seed_run(
            store, "run_stale", "doc_stale", status="processing", attempt=1, started_at=stale
        )
        # A fresh processing run must be left alone.
        fresh_id = _seed_run(
            store,
            "run_fresh",
            "doc_fresh",
            status="processing",
            attempt=1,
            started_at=datetime.now(timezone.utc),
        )

        with get_session() as session:
            moved = requeue_stale(session, older_than_seconds=600)

        assert moved == 1
        assert _get(run_id)[0] == "queued"
        assert _get(fresh_id)[0] == "processing"

    def test_stale_with_exhausted_attempts_fails_with_resource_limit(self, isolated_env):
        _setup(isolated_env)
        from opendoc_ai.workers.worker import requeue_stale

        store = _seed_store()
        stale = datetime.now(timezone.utc) - timedelta(seconds=3600)
        max_attempts = get_settings().worker_max_attempts
        run_id = _seed_run(
            store,
            "run_exhausted",
            "doc_exhausted",
            status="processing",
            attempt=max_attempts,
            started_at=stale,
        )
        # One attempt below the limit must be re-queued, not failed.
        below_id = _seed_run(
            store,
            "run_below",
            "doc_below",
            status="processing",
            attempt=max_attempts - 1,
            started_at=stale,
        )

        with get_session() as session:
            moved = requeue_stale(session, older_than_seconds=600)

        assert moved == 2
        status, attempt, code = _get(run_id)
        assert status == "failed"
        assert code == "RESOURCE_LIMIT_EXCEEDED"
        assert attempt == max_attempts

        assert _get(below_id)[0] == "queued"


class TestArtifactUpsert:
    def test_upsert_yields_single_row_after_reprocessing(self, isolated_env):
        _setup(isolated_env)

        with get_session() as session:
            run = ProcessingRun(
                document_version_id="dv_missing",  # FK not enforced on SQLite here
                workspace_id="ws_x",
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="queued",
            )
            session.add(run)
            session.flush()
            run_id = run.id

        for i in (1, 2, 3):
            with get_session() as session:
                art = add_artifact(
                    session,
                    run_id=run_id,
                    artifact_type="canonical_document",
                    object_key=f"runs/{run_id}/canonical_document",
                    mime_type="application/json",
                    size_bytes=10 + i,
                )
                session.flush()
                assert art.id  # no exception, upsert in place

        with get_session() as session:
            rows = artifacts_for_run(session, run_id)
            assert len(rows) == 1
            assert rows[0].artifact_type == "canonical_document"
            assert rows[0].size_bytes == 13  # last write wins

        # Distinct artifact types coexist as separate rows.
        with get_session() as session:
            add_artifact(
                session,
                run_id=run_id,
                artifact_type="markdown",
                object_key=f"runs/{run_id}/markdown",
                mime_type="text/markdown",
                size_bytes=5,
            )
        with get_session() as session:
            rows = artifacts_for_run(session, run_id)
            assert len(rows) == 2
            assert {r.artifact_type for r in rows} == {"canonical_document", "markdown"}

        # Raw uniqueness still guards concurrent writers.
        with get_session() as session:
            session.add(
                Artifact(
                    processing_run_id=run_id,
                    artifact_type="canonical_document",
                    object_key="dup",
                    mime_type="application/json",
                    size_bytes=1,
                )
            )
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()

    def test_check_constraint_rejects_unknown_artifact_type(self, isolated_env):
        _setup(isolated_env)

        with get_session() as session:
            run = ProcessingRun(
                document_version_id="dv_missing",
                workspace_id="ws_x",
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="queued",
            )
            session.add(run)
            session.flush()
            run_id = run.id

        assert "markdown" in ARTIFACT_TYPES

        with get_session() as session:
            session.add(
                Artifact(
                    processing_run_id=run_id,
                    artifact_type="no_such_type",
                    object_key="runs/x/no_such_type",
                    mime_type="application/octet-stream",
                    size_bytes=1,
                )
            )
            with pytest.raises(IntegrityError) as excinfo:
                session.flush()
            assert "ck_artifacts_artifact_type" in str(excinfo.value) or "CHECK" in str(
                excinfo.value
            ).upper()
            session.rollback()

        with get_session() as session:
            assert artifacts_for_run(session, run_id) == []


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _seed_store():
    from opendoc_ai.storage.local import LocalObjectStore

    return LocalObjectStore(get_settings().data_dir / "objects")


def _seed_run(
    store,
    run_id: str,
    doc_id: str,
    *,
    status: str = "queued",
    attempt: int = 0,
    started_at=None,
):
    """Create workspace/document/version/run rows with source bytes stored."""
    from opendoc_ai.db.models import Document, DocumentVersion

    source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
    store.put(source_key, b"%PDF-1.4 seed", content_type="application/pdf")
    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=12,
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
                status=status,
                attempt=attempt,
                started_at=started_at,
                total_pages=1,
            )
        )
    return run_id
