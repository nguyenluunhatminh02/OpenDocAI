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


def test_complete_succeeds_when_bytes_uploaded_out_of_band(client, tmp_path):
    """Presigned path: bytes land in storage without going through put_upload_bytes.

    Simulates the browser PUT-ing directly to S3: write to the quarantine key
    without calling PUT /api/v1/uploads/{id}, then complete must succeed and
    the Document must record the real size from promote.
    """
    hdrs = {"X-Workspace": "ws_two"}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    upload_id = body["upload_id"]
    quarantine_key = body["quarantine_key"]

    data = (FIXTURES / "simple.pdf").read_bytes()
    # Direct-to-storage write (no API PUT) — size_bytes stays None in session.
    import opendoc_ai.api.app as api_app

    api_app._store().put(quarantine_key, data, content_type="application/pdf")

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes is None

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 202, done.text
    assert done.json()["processing_run_id"].startswith("run_")
    assert done.json()["status"] == "queued"

    from opendoc_ai.db.session import get_session
    from opendoc_ai.db.models import Document

    with get_session() as session:
        doc = session.get(Document, done.json()["document_id"])
        assert doc is not None
        assert doc.file_size_bytes == len(data)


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


def _store_keys() -> list[str]:
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    store = LocalObjectStore(get_settings().data_dir / "objects")
    root = store.root
    return [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]


def _seeded_session(client, filename="simple.pdf"):
    hdrs = {"X-Workspace": "ws_two"}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"], content=data, headers={**hdrs, "Content-Type": "application/pdf"}
    )
    assert put.status_code == 200, put.text
    return hdrs, body["upload_id"], data


def test_complete_upload_quota_exceeded_leaves_no_orphan(client, monkeypatch):
    """507 on /complete must not promote into validated/ nor create a Document."""
    hdrs, upload_id, data = _seeded_session(client)

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 507, done.text
    body = done.json()
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert body["details"]["incoming_bytes"] == len(data)

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    from sqlalchemy import func, select

    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_two")
        count = session.scalar(
            select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
        )
    assert count == 0


def test_complete_upload_db_failure_after_promote_deletes_validated(client, monkeypatch):
    """If the DB commit fails after promote on /complete, the object is deleted."""
    hdrs, upload_id, _data = _seeded_session(client)

    import opendoc_ai.api.app as api_app

    real_get_session = api_app.get_session
    calls = {"n": 0}

    def flaky_get_session():
        calls["n"] += 1
        # 1 = _load_upload_session, 2 = quota pre-check, 3 = post-promote DB insert.
        if calls["n"] >= 3:
            raise RuntimeError("simulated commit failure")
        return real_get_session()

    monkeypatch.setattr(api_app, "get_session", flaky_get_session)

    with pytest.raises(RuntimeError):
        client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    from sqlalchemy import func, select

    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with real_get_session() as session:
        ws = ensure_workspace(session, "ws_two")
        count = session.scalar(
            select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
        )
    assert count == 0
