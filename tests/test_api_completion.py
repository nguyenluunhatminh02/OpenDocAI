"""Tests for DELETE /documents, GET /documents/{id}/runs, GET /runs/{id}/pages/{n}, SSE mount."""

from __future__ import annotations

import importlib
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


def _upload(client, name: str, workspace: str = "default"):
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


def test_delete_document_soft_deletes(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_a"})
    assert del_resp.status_code == 200, del_resp.text
    body = del_resp.json()
    assert body["status"] == "deleted"
    assert body["document_id"] == doc_id
    assert "deleted_at" in body

    # Document no longer appears in list
    listing = client.get("/api/v1/documents", headers={"X-Workspace": "ws_a"}).json()
    ids = [d["document_id"] for d in listing["items"]]
    assert doc_id not in ids


def test_get_document_after_delete_returns_404(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_a"})
    assert del_resp.status_code == 200, del_resp.text

    get_resp = client.get(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_a"})
    assert get_resp.status_code == 404
    assert get_resp.json()["message"] == "document_not_found"


def test_list_runs_after_delete_returns_404(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_a"})
    assert del_resp.status_code == 200, del_resp.text

    runs_resp = client.get(f"/api/v1/documents/{doc_id}/runs", headers={"X-Workspace": "ws_a"})
    assert runs_resp.status_code == 404
    assert runs_resp.json()["message"] == "document_not_found"


def test_reprocess_after_delete_returns_404(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_a"})
    assert del_resp.status_code == 200, del_resp.text

    proc_resp = client.post(f"/api/v1/documents/{doc_id}/process", headers={"X-Workspace": "ws_a"})
    assert proc_resp.status_code == 404
    assert proc_resp.json()["message"] == "document_not_found"


def test_delete_document_wrong_workspace(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    # Different workspace -> 404
    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_b"})
    assert del_resp.status_code == 404


def test_delete_document_not_found(client):
    del_resp = client.delete("/api/v1/documents/doc_does_not_exist", headers={"X-Workspace": "default"})
    assert del_resp.status_code == 404


def test_list_document_runs(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]
    run_id = resp.json()["processing_run_id"]

    runs_resp = client.get(f"/api/v1/documents/{doc_id}/runs", headers={"X-Workspace": "ws_a"})
    assert runs_resp.status_code == 200
    body = runs_resp.json()
    assert body["document_id"] == doc_id
    assert len(body["items"]) >= 1
    assert any(r["processing_run_id"] == run_id for r in body["items"])


def test_list_document_runs_wrong_workspace(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    doc_id = resp.json()["document_id"]

    runs_resp = client.get(f"/api/v1/documents/{doc_id}/runs", headers={"X-Workspace": "ws_b"})
    assert runs_resp.status_code == 404


def test_get_page_after_processing(client):
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    _drain_worker()

    page_resp = client.get(f"/api/v1/runs/{run_id}/pages/1")
    assert page_resp.status_code == 200
    body = page_resp.json()
    assert "page" in body
    assert body["page"]["page_number"] == 1


def test_get_page_not_ready(client):
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    # Not processed yet -> 409
    page_resp = client.get(f"/api/v1/runs/{run_id}/pages/1")
    assert page_resp.status_code == 409


def test_get_page_missing_run(client):
    page_resp = client.get("/api/v1/runs/run_nonexistent/pages/1")
    assert page_resp.status_code == 404


def test_get_page_not_found(client):
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    _drain_worker()

    page_resp = client.get(f"/api/v1/runs/{run_id}/pages/999")
    assert page_resp.status_code == 404


def test_sse_router_mounted(client):
    # Verify the SSE endpoint is accessible on the main app
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]

    # SSE endpoint should exist - make a request with short timeout
    # If the route isn't mounted, we'd get 404
    sse_resp = client.get(f"/api/v1/runs/{run_id}/events?max_seconds=0.1")
    # Should not be 404 (route exists)
    assert sse_resp.status_code != 404, "SSE route not mounted"
