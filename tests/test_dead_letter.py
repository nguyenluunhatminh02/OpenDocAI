"""Dead-letter / terminal failure semantics (Master Plan §9.5, §18.1, §19.4).

Covers:
- max attempts exhausted -> run becomes terminal failed (DLQ-equivalent)
- error_code / error_message_safe are recorded
- no infinite retry after terminal failure
"""

from __future__ import annotations

import importlib
from datetime import datetime, timezone

import pytest

from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.storage.local import LocalObjectStore


def _setup(isolated_env):
    init_db()
    with get_session() as session:
        ensure_workspace(session)


def _make_run(
    *,
    run_id: str = "run_dead_1",
    doc_id: str = "doc_dead_1",
    status: str = "queued",
    attempt: int = 0,
    source_key: str = "validated/default/doc_dead_1/dv_dead_1/source.pdf",
) -> str:
    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="dead.pdf",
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
                total_pages=1,
            )
        )
    return run_id


def test_max_attempts_moves_to_failed_with_error_code(isolated_env, monkeypatch):
    _setup(isolated_env)
    from opendoc_ai.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "worker_max_attempts", 2)
    run_id = _make_run(run_id="run_dl_max", doc_id="doc_dl_max", attempt=1)

    # Missing source object => process_one raises and records failure.
    store = LocalObjectStore(settings.data_dir / "objects")
    from opendoc_ai.workers.worker import process_one

    worked = process_one(store)
    assert worked is True

    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run is not None
        assert run.status == "failed"
        # attempt was incremented by claim_next_run to 2, which equals max_attempts.
        assert run.attempt == 2
        assert run.error_code  # populated
        assert run.error_message_safe
        assert run.completed_at is not None


def test_dead_letter_is_terminal_no_requeue(isolated_env):
    """A failed run must not be picked up again by the worker."""
    _setup(isolated_env)
    from opendoc_ai.config import get_settings
    from opendoc_ai.workers.worker import process_one

    run_id = _make_run(run_id="run_dl_term", doc_id="doc_dl_term", status="failed", attempt=3)
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        run.error_code = "INTERNAL_ERROR"
        run.error_message_safe = "boom"
        run.completed_at = datetime.now(timezone.utc)

    store = LocalObjectStore(get_settings().data_dir / "objects")
    worked = process_one(store)
    assert worked is False  # no queued work

    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run.status == "failed"
        assert run.attempt == 3
        assert run.error_code == "INTERNAL_ERROR"


def test_requeue_stale_exhausted_attempts_becomes_dead_letter(isolated_env, monkeypatch):
    """Stale processing run that already exhausted attempts => failed (DLQ)."""
    _setup(isolated_env)
    from opendoc_ai.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_max_attempts", 3)
    run_id = _make_run(run_id="run_dl_stale", doc_id="doc_dl_stale", status="processing", attempt=3)
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        # old heartbeat
        run.started_at = datetime(2020, 1, 1, tzinfo=timezone.utc)

    from opendoc_ai.workers.worker import requeue_stale

    with get_session() as session:
        n = requeue_stale(session, older_than_seconds=60)
        assert n == 1
        run = session.get(ProcessingRun, run_id)
        assert run.status == "failed"
        assert run.error_code == "RESOURCE_LIMIT_EXCEEDED"
        assert "max attempts" in (run.error_message_safe or "").lower()


def test_error_code_is_safe_and_bounded(isolated_env, monkeypatch):
    _setup(isolated_env)
    from opendoc_ai.config import get_settings
    from opendoc_ai.workers import worker as worker_mod

    settings = get_settings()
    monkeypatch.setattr(settings, "worker_max_attempts", 1)
    run_id = _make_run(
        run_id="run_dl_code",
        doc_id="doc_dl_code",
        attempt=0,
        source_key="validated/default/doc_dl_code/dv_doc_dl_code/source.pdf",
    )

    class VeryLongNamedException(RuntimeError):
        pass

    def boom(*args, **kwargs):
        raise VeryLongNamedException("secret-path=/etc/passwd should not leak; " + ("x" * 1000))

    monkeypatch.setattr(worker_mod, "run_pipeline", boom)
    # Need source bytes present so failure comes from pipeline, not missing source.
    store = LocalObjectStore(settings.data_dir / "objects")
    store.put("validated/default/doc_dl_code/dv_doc_dl_code/source.pdf", b"%PDF-1.4 fake")

    assert worker_mod.process_one(store) is True
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run.status == "failed"
        assert run.error_code == "VERYLONGNAMEDEXCEPTION".upper()[:64]
        assert len(run.error_code) <= 64
        assert run.error_message_safe is not None
        assert len(run.error_message_safe) <= 500
