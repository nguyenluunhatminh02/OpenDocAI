"""Edge cases for the two-step upload session flow (§13.2)."""

from __future__ import annotations

import importlib
import time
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


def _create_session(client, *, filename: str = "simple.pdf", workspace: str = "ws_edge"):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers={"X-Workspace": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_put_exceeding_max_bytes_is_413(client, monkeypatch):
    monkeypatch.setenv("OPENDOC_MAX_UPLOAD_BYTES", "16")
    from opendoc_ai.config import get_settings

    get_settings.cache_clear()

    hdrs = {"X-Workspace": "ws_edge"}
    body = _create_session(client, workspace="ws_edge")
    put = client.put(
        body["upload_url"],
        content=b"x" * 17,
        headers={**hdrs, "Content-Type": "application/pdf"},
    )
    assert put.status_code == 413, put.text
    assert put.json()["code"] == "FILE_TOO_LARGE"


def test_complete_with_expired_session_is_404(client):
    import opendoc_ai.api.app as api_app

    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    # Force the session past its TTL; complete prunes expired entries first.
    api_app._UPLOAD_SESSIONS[upload_id]["expires_at"] = time.time() - 1.0

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code == 404, done.text
    assert done.json()["code"] == "NOT_FOUND"


def test_double_complete_same_upload_id_is_404(client):
    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    first = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert first.status_code == 202, first.text

    second = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert second.status_code == 404, second.text
    assert second.json()["code"] == "NOT_FOUND"


def test_put_twice_overwrites_final_size(client):
    import opendoc_ai.api.app as api_app

    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]
    hdrs = {"X-Workspace": "ws_edge", "Content-Type": "application/pdf"}

    first_bytes = (FIXTURES / "simple.pdf").read_bytes()
    put1 = client.put(body["upload_url"], content=first_bytes, headers=hdrs)
    assert put1.status_code == 200, put1.text
    assert put1.json()["size_bytes"] == len(first_bytes)

    second_bytes = (FIXTURES / "blank.pdf").read_bytes()
    assert len(second_bytes) != len(first_bytes)
    put2 = client.put(body["upload_url"], content=second_bytes, headers=hdrs)
    assert put2.status_code == 200, put2.text
    assert put2.json()["size_bytes"] == len(second_bytes)

    session_info = api_app._UPLOAD_SESSIONS[upload_id]
    assert session_info["size_bytes"] == len(second_bytes)
    assert session_info["sha256"] is not None

    # Complete promotes the overwritten (second) payload, not the first.
    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code == 202, done.text

    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document

    with get_session() as session:
        doc = session.get(Document, done.json()["document_id"])
        assert doc is not None
        assert doc.file_size_bytes == len(second_bytes)


def test_complete_workspace_mismatch_is_404(client):
    body = _create_session(client, workspace="ws_owner")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_owner", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_intruder"},
    )
    assert done.status_code == 404, done.text
    assert done.json()["code"] == "NOT_FOUND"


def test_put_non_pdf_bytes_then_complete(client):
    body = _create_session(client, filename="fake.pdf", workspace="ws_edge")
    upload_id = body["upload_id"]
    put = client.put(
        body["upload_url"],
        content=b"definitely not a pdf",
        headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code in (415, 422), done.text
    assert done.json()["code"] in (
        "UNSUPPORTED_FORMAT",
        "INVALID_INPUT",
        "INVALID_FILE",
        "FILE_TOO_LARGE",
    )
