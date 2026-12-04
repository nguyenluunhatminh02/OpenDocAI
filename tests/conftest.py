"""Shared fixtures for retry/idempotency and integration tests.

Opt-in only: existing test modules keep their own isolated client/db fixtures,
so nothing here runs automatically (no autouse).
"""

from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """Per-test OPENDOC_* settings + fresh DB engine/session caches."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "3")
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    yield tmp_path

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


@pytest.fixture()
def app_client(isolated_env):
    """FastAPI TestClient on a freshly reloaded app (clears idempotency cache)."""
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as client:
        yield client


@pytest.fixture()
def store(isolated_env):
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    return LocalObjectStore(get_settings().data_dir / "objects")


@pytest.fixture()
def drain(store):
    """Run process_one until the queue is empty; returns jobs processed."""
    from opendoc_ai.workers.worker import process_one

    def _drain(max_jobs: int = 10) -> int:
        processed = 0
        for _ in range(max_jobs):
            if not process_one(store):
                break
            processed += 1
        return processed

    return _drain


@pytest.fixture()
def make_run(isolated_env, store):
    """Seed workspace/document/version/run rows; optionally store source bytes."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    def _make(
        *,
        run_id: str,
        doc_id: str,
        status: str = "queued",
        attempt: int = 0,
        started_at=None,
        source_bytes: bytes | None = None,
    ) -> str:
        source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
        with get_session() as session:
            ws = ensure_workspace(session)
            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name=f"{doc_id}.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=len(source_bytes or b""),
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
        if source_bytes is not None:
            store.put(source_key, source_bytes, content_type="application/pdf")
        return run_id

    return _make
