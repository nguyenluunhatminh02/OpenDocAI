"""Soft-deleted documents must not leak content.

HIGH: DELETE /documents/{id} soft-deletes the Document, but run
result/export/artifact/page endpoints still served content and RAG search
still returned the document's chunks.

Contract enforced here:
- GET run result/export/artifacts/pages (+ page image) return 410 GONE with
  the production error envelope when the parent document is soft-deleted.
- ``rag.store.search`` joins/filters ``documents.deleted_at is null`` so
  chunks of a soft-deleted document never surface.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    import opendoc_ai.api.app as api_app
    importlib.reload(api_app)

    with TestClient(api_app.app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _upload(client, name: str = "simple.pdf", workspace: str = "ws_a"):
    data = (FIXTURES / name).read_bytes()
    return client.post(
        "/api/v1/documents",
        files={"file": (name, data, "application/pdf")},
        headers={"X-Workspace": workspace},
    )


def _drain_worker(max_jobs: int = 5):
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.workers.worker import process_one

    store = LocalObjectStore(get_settings().data_dir / "objects")
    for _ in range(max_jobs):
        if not process_one(store):
            break


def _upload_process_delete(client, workspace: str = "ws_a"):
    """Upload, run the pipeline to completion, then soft-delete the doc.

    Returns (run_id, document_id).
    """
    resp = _upload(client, workspace=workspace)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    run_id = body["processing_run_id"]
    doc_id = body["document_id"]
    _drain_worker()

    # Sanity: content is served while the document is alive.
    ok = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": workspace})
    assert ok.status_code == 200, ok.text

    dele = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": workspace})
    assert dele.status_code == 200, dele.text
    return run_id, doc_id


def _assert_gone(resp):
    assert resp.status_code == 410, resp.text
    body = resp.json()
    assert body["code"] == "DOCUMENT_DELETED"
    assert body["message"] == "document_deleted"
    assert body["request_id"]


def test_run_result_gone_after_soft_delete(client):
    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_a"})
    _assert_gone(resp)
    # No canonical content leaked in the body.
    assert "Hello OpenDoc" not in resp.text


def test_run_export_gone_after_soft_delete(client):
    run_id, _ = _upload_process_delete(client)
    for fmt in ("md", "json", "txt"):
        resp = client.get(
            f"/api/v1/runs/{run_id}/export",
            params={"format": fmt},
            headers={"X-Workspace": "ws_a"},
        )
        _assert_gone(resp)
        assert "Hello OpenDoc" not in resp.text


def test_run_artifacts_gone_after_soft_delete(client):
    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}/artifacts", headers={"X-Workspace": "ws_a"})
    _assert_gone(resp)
    assert "items" not in resp.json()


def test_run_page_and_page_image_gone_after_soft_delete(client):
    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}/pages/1", headers={"X-Workspace": "ws_a"})
    _assert_gone(resp)
    assert "page" not in resp.json()

    img = client.get(
        f"/api/v1/runs/{run_id}/pages/1/image", headers={"X-Workspace": "ws_a"}
    )
    assert img.status_code == 410, img.text
    assert img.json()["code"] == "DOCUMENT_DELETED"


def test_run_endpoints_still_200_before_delete(client):
    """Control: endpoints work normally while the document is alive."""
    resp = _upload(client, workspace="default")
    run_id = resp.json()["processing_run_id"]
    _drain_worker()

    assert (
        client.get(f"/api/v1/runs/{run_id}/result").status_code == 200
    )
    assert (
        client.get(f"/api/v1/runs/{run_id}/export?format=md").status_code == 200
    )
    assert client.get(f"/api/v1/runs/{run_id}/artifacts").status_code == 200
    assert client.get(f"/api/v1/runs/{run_id}/pages/1").status_code == 200


def test_missing_run_still_404_after_soft_delete_contract(client):
    """410 only applies to runs of deleted docs; unknown runs stay 404."""
    resp = client.get("/api/v1/runs/run_nonexistent/result")
    assert resp.status_code == 404
    assert resp.json()["code"] == "RUN_NOT_FOUND"


def test_search_excludes_soft_deleted_document_chunks(isolated_env):
    """rag.store.search must join documents.deleted_at is null."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace
    from opendoc_ai.rag import Chunk, save_chunks, search

    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, "default")
        for doc_id, marker in (("doc_alive", "alivecorpus"), ("doc_gone", "gone")):
            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name=f"{doc_id}.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=1024,
                    sha256="0" * 64,
                    status="succeeded",
                )
            )
        session.flush()
        save_chunks(
            session,
            ws.id,
            "doc_alive",
            None,
            [Chunk(text="alivecorpus invoice report", page=1, element_ids=["a"], chunk_index=0)],
        )
        save_chunks(
            session,
            ws.id,
            "doc_gone",
            None,
            [Chunk(text="gone invoice report", page=1, element_ids=["g"], chunk_index=0)],
        )

        # Soft-delete doc_gone.
        gone = session.get(Document, "doc_gone")
        gone.deleted_at = datetime.now(timezone.utc)
        session.flush()

        # Shared term: only the alive doc's chunk may surface.
        hits = search(session, ws.id, "invoice", top_k=10)
        assert hits, "alive document chunk must still be searchable"
        assert all(h.document_id == "doc_alive" for h in hits)
        assert all("gone" not in h.text for h in hits)

        # Distinctive term of the deleted doc: no hits at all.
        assert search(session, ws.id, "gone", top_k=10) == []
