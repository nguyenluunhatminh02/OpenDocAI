"""End-to-end: upload -> worker -> result/export, plus validation and isolation."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Isolate each test in its own data dir + sqlite db.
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


def test_upload_full_flow(client):
    resp = _upload(client, "simple.pdf")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    run_id = body["processing_run_id"]

    _drain_worker()

    status = client.get(f"/api/v1/runs/{run_id}").json()
    assert status["status"] in ("succeeded", "review_required"), status

    result = client.get(f"/api/v1/runs/{run_id}/result")
    assert result.status_code == 200
    doc = result.json()
    assert doc["schema_version"] == "1.0"
    assert any("Hello OpenDoc" in (el["text"]) for el in doc["pages"][0]["elements"])

    md = client.get(f"/api/v1/runs/{run_id}/export?format=md")
    assert md.status_code == 200 and "Hello OpenDoc" in md.text

    arts = client.get(f"/api/v1/runs/{run_id}/artifacts").json()["items"]
    types = {a["artifact_type"] for a in arts}
    assert {"canonical_document", "markdown", "manifest"} <= types


def test_reject_non_pdf(client):
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("evil.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert resp.status_code in (415, 422)
    assert resp.json()["code"] in ("UNSUPPORTED_FORMAT", "INVALID_FILE")


def test_reject_mime_mismatch(client):
    data = (FIXTURES / "simple.pdf").read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("x.pdf", data, "image/png")},
    )
    assert resp.status_code == 422


def test_tenant_isolation(client):
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    run_id = resp.json()["processing_run_id"]
    _drain_worker()

    # Same run id, different workspace -> 404.
    other = client.get(f"/api/v1/runs/{run_id}", headers={"X-Workspace": "ws_b"})
    assert other.status_code == 404


def test_result_conflict_before_processing(client):
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    # Not processed yet -> 409.
    result = client.get(f"/api/v1/runs/{run_id}/result")
    assert result.status_code == 409
