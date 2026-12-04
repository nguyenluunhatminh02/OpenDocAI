"""Two-step upload: create session -> PUT bytes -> complete-upload (§13.2)."""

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


def test_two_step_upload_happy_path(client):
    hdrs = {"X-Workspace": "ws_two"}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["upload_id"].startswith("upl_")
    assert body["quarantine_key"].startswith("quarantine/ws_two/")

    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(body["upload_url"], content=data, headers={**hdrs, "Content-Type": "application/pdf"})
    assert put.status_code == 200, put.text
    assert put.json()["size_bytes"] == len(data)

    done = client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=hdrs)
    assert done.status_code == 202, done.text
    assert done.json()["processing_run_id"].startswith("run_")
    assert done.json()["status"] == "queued"


def test_complete_without_bytes_is_409(client):
    hdrs = {"X-Workspace": "ws_two"}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    upload_id = r.json()["upload_id"]
    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 409


def test_upload_session_is_workspace_scoped(client):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf"},
        headers={"X-Workspace": "ws_a"},
    )
    upload_id = r.json()["upload_id"]
    put = client.put(
        f"/api/v1/uploads/{upload_id}",
        content=b"%PDF-1.4",
        headers={"X-Workspace": "ws_b", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 404


def test_unknown_upload_session_is_404(client):
    assert client.post("/api/v1/uploads/upl_nope/complete").status_code == 404


def test_complete_rejects_invalid_bytes(client):
    hdrs = {"X-Workspace": "ws_two"}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "fake.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    upload_id = r.json()["upload_id"]
    client.put(f"/api/v1/uploads/{upload_id}", content=b"not a pdf", headers=hdrs)
    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code in (415, 422)
