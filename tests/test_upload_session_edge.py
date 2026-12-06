"""Edge cases for the two-step upload session flow (§13.2)."""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


def _aware(dt: datetime) -> datetime:
    """SQLite returns naive datetimes even for DateTime(timezone=True)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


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
    from datetime import datetime, timedelta, timezone

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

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
    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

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

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes == len(second_bytes)
        assert row.sha256 is not None

    # Complete promotes the overwritten (second) payload, not the first.
    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code == 202, done.text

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


def test_session_survives_process_restart(client):
    """Regression: create on replica A, PUT/complete on replica B (same DB).

    The old in-process dict made this 404; sessions now live in the DB.
    """
    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()

    # Simulate a second API process: re-import the app module (fresh module
    # state) against the same tmp SQLite file + data dir.
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as client_b:
        put = client_b.put(
            f"/api/v1/uploads/{upload_id}",
            content=data,
            headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
        )
        assert put.status_code == 200, put.text
        done = client_b.post(
            f"/api/v1/uploads/{upload_id}/complete",
            headers={"X-Workspace": "ws_edge"},
        )
        assert done.status_code == 202, done.text
        assert done.json()["processing_run_id"].startswith("run_")


def test_session_state_lives_in_db_not_memory(client):
    """After create the row exists in upload_sessions; complete deletes it."""
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.workspace_id == "ws_edge"
        assert row.filename == "simple.pdf"
        assert row.content_type == "application/pdf"
        assert row.quarantine_key == body["quarantine_key"]
        assert row.size_bytes is None

    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes == len(data)
        assert row.sha256 == put.json()["sha256"]

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code == 202, done.text

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None


def test_session_ttl_is_900_seconds(client):
    from datetime import timedelta

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        ttl = (_aware(row.expires_at) - _aware(row.created_at)).total_seconds()
    assert abs(ttl - 900.0) < 2.0, f"expected ~900s TTL, got {ttl}"


def test_expired_session_prunes_on_put_and_row_is_deleted(client):
    from datetime import timedelta

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create_session(client, workspace="ws_edge")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    put = client.put(
        body["upload_url"],
        content=b"%PDF-1.4",
        headers={"X-Workspace": "ws_edge", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 404, put.text
    assert put.json()["code"] == "NOT_FOUND"

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_edge"},
    )
    assert done.status_code == 404, done.text

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None


def test_upload_sessions_table_registered(client):
    from opendoc_ai.db.session import Base, init_db

    init_db()
    assert "upload_sessions" in Base.metadata.tables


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
