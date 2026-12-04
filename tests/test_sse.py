"""Tests for the SSE run-events endpoint (opendoc_ai.api.sse)."""

from __future__ import annotations

import importlib
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@asynccontextmanager
async def _lifespan(app: FastAPI):
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ensure_workspace(session)
    yield


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Isolated DB per test, with only the SSE router mounted."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    import opendoc_ai.api.sse as sse

    importlib.reload(sse)

    app = FastAPI(lifespan=_lifespan)
    app.include_router(sse.router)

    with TestClient(app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _seed_run(status: str = "succeeded", workspace: str = "default") -> str:
    """Insert a document/version/run directly and return the run id."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    suffix = uuid.uuid4().hex[:12]
    doc_id = f"doc_{suffix}"
    version_id = f"dv_{suffix}"
    run_id = f"run_{suffix}"

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name="sample.pdf",
                mime_type="application/pdf",
                file_size_bytes=16,
                sha256="0" * 64,
                status=status,
            )
        )
        session.add(
            DocumentVersion(
                id=version_id,
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/{workspace}/{doc_id}/{version_id}/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=version_id,
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status=status,
                stage="done" if status == "succeeded" else "parse",
                completed_pages=1 if status == "succeeded" else 0,
                total_pages=1,
            )
        )
    return run_id


def _stream(client, run_id: str, workspace: str = "default", **params):
    return client.get(
        f"/api/v1/runs/{run_id}/events",
        params=params,
        headers={"X-Workspace": workspace},
    )


def test_completed_run_emits_terminal_status_event(client):
    run_id = _seed_run(status="succeeded")

    resp = _stream(client, run_id)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    body = resp.text
    # SSE framing is present and the terminal status is reported.
    assert "event: status" in body
    assert "data:" in body
    assert "event: end" in body
    assert "succeeded" in body


def test_non_terminal_run_times_out_quickly(client):
    run_id = _seed_run(status="processing")

    # Small max duration keeps the test fast; the stream must stop on timeout.
    resp = _stream(client, run_id, max_seconds=0.2, poll_interval=0.05)

    assert resp.status_code == 200
    body = resp.text
    assert "event: status" in body
    assert "processing" in body
    assert "event: timeout" in body
    # A non-terminal run must not claim it ended successfully.
    assert "event: end" not in body


def test_review_required_is_terminal(client):
    run_id = _seed_run(status="review_required")

    resp = _stream(client, run_id, max_seconds=0.2, poll_interval=0.05)

    assert resp.status_code == 200
    body = resp.text
    assert "review_required" in body
    assert "event: end" in body


def test_unknown_run_returns_404(client):
    resp = _stream(client, "run_does_not_exist")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "run_not_found"


def test_workspace_isolation(client):
    run_id = _seed_run(status="succeeded", workspace="ws_a")

    # Same run id requested from another workspace must not be visible.
    resp = _stream(client, run_id, workspace="ws_b")

    assert resp.status_code == 404
