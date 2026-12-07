"""Periodic stale-run requeue inside the worker loop (Master Plan §17.3).

``requeue_stale`` used to run only at startup, so a run orphaned in
``processing`` by a crash stayed stuck until the worker restarted. The loop
now drives ``maybe_requeue_stale`` on every tick; these tests exercise that
helper directly (no infinite loop).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.workers.worker import maybe_requeue_stale


def _setup(isolated_env):
    init_db()
    with get_session() as session:
        ensure_workspace(session)


def _make_stale_run(*, run_id: str, doc_id: str, attempt: int = 1) -> str:
    """Seed a ``processing`` run whose ``started_at`` is an hour old."""
    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="stale.pdf",
                mime_type="application/pdf",
                file_size_bytes=1,
                sha256="0" * 64,
                status="processing",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/default/{doc_id}/dv_{doc_id}/source.pdf",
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
                status="processing",
                attempt=attempt,
                total_pages=1,
                started_at=datetime.now(timezone.utc) - timedelta(seconds=3600),
            )
        )
    return run_id


def _status(run_id: str) -> str:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status


def test_loop_tick_requeues_stale_processing_run(isolated_env):
    """After a due loop tick, a stale ``processing`` run is back to ``queued``."""
    _setup(isolated_env)
    run_id = _make_stale_run(run_id="run_periodic_stale", doc_id="doc_periodic_stale")
    assert _status(run_id) == "processing"

    # last sweep was one interval ago => this tick is due.
    last_requeue_at = 0.0
    ran, new_last = maybe_requeue_stale(
        last_requeue_at, now=120.0, interval_seconds=60.0
    )

    assert ran is True
    assert new_last == 120.0
    assert _status(run_id) == "queued"


def test_loop_tick_skips_sweep_inside_interval(isolated_env):
    """Within the interval the helper must not touch the DB (stays processing)."""
    _setup(isolated_env)
    run_id = _make_stale_run(run_id="run_periodic_fresh", doc_id="doc_periodic_fresh")

    # Last sweep 10s ago, interval 60s => not due yet.
    ran, new_last = maybe_requeue_stale(
        100.0, now=110.0, interval_seconds=60.0
    )

    assert ran is False
    assert new_last == 100.0
    assert _status(run_id) == "processing"


def test_loop_tick_respects_max_attempts(isolated_env, monkeypatch):
    """A due tick still dead-letters a stale run with exhausted attempts."""
    _setup(isolated_env)
    from opendoc_ai.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_max_attempts", 3)
    run_id = _make_stale_run(
        run_id="run_periodic_exhausted", doc_id="doc_periodic_exhausted", attempt=3
    )

    ran, _ = maybe_requeue_stale(0.0, now=120.0, interval_seconds=60.0)

    assert ran is True
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run.status == "failed"
        assert run.error_code == "RESOURCE_LIMIT_EXCEEDED"
