"""DB-backed upload sessions (multi-replica / restart persistence).

These tests fail if upload-session state reverts to an in-process dict
(``_UPLOAD_SESSIONS``): they require rows in ``upload_sessions`` and that a
freshly reloaded app process can still PUT/complete a session created earlier.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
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


def _create(client, *, filename: str = "simple.pdf", workspace: str = "ws_db"):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers={"X-Workspace": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_upload_sessions_table_is_registered():
    """Model must ship with the metadata so init_db creates the table."""
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import Base, init_db

    init_db()
    assert "upload_sessions" in Base.metadata.tables
    assert Base.metadata.tables["upload_sessions"] is UploadSession.__table__
    cols = Base.metadata.tables["upload_sessions"].c
    for name in (
        "id",
        "workspace_id",
        "filename",
        "content_type",
        "quarantine_key",
        "size_bytes",
        "sha256",
        "created_at",
        "expires_at",
    ):
        assert name in cols, f"missing column {name}"


def test_no_in_process_upload_session_dict():
    """The fix must not keep a process-local session map."""
    import opendoc_ai.api.app as api_app

    assert not hasattr(
        api_app, "_UPLOAD_SESSIONS"
    ), "upload sessions must live in the DB, not _UPLOAD_SESSIONS"
    assert hasattr(api_app, "_load_upload_session")
    assert hasattr(api_app, "_delete_upload_session")


def test_create_session_persists_row_in_database(client):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, filename="simple.pdf", workspace="ws_db")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None, "create must insert an upload_sessions row"
        assert row.id == upload_id
        assert row.workspace_id == "ws_db"
        assert row.filename == "simple.pdf"
        assert row.content_type == "application/pdf"
        assert row.quarantine_key == body["quarantine_key"]
        assert row.size_bytes is None
        assert row.sha256 is None
        # TTL stored in the row must match the advertised expires_at (~900s).
        created = _aware(row.created_at)
        expires = _aware(row.expires_at)
        ttl = (expires - created).total_seconds()
        assert abs(ttl - 900.0) < 2.0, f"expected ~900s DB TTL, got {ttl}"
        # Response epoch must agree with the stored expiry.
        resp_exp = datetime.fromisoformat(body["expires_at"])
        if resp_exp.tzinfo is None:
            resp_exp = resp_exp.replace(tzinfo=timezone.utc)
        assert abs((resp_exp - expires).total_seconds()) < 2.0


def test_put_then_complete_state_lives_in_db(client):
    from opendoc_ai.db.models import Document, UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_db", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None, "session row must survive PUT"
        assert row.size_bytes == len(data)
        assert row.sha256 == put.json()["sha256"]

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_db"},
    )
    assert done.status_code == 202, done.text
    doc_id = done.json()["document_id"]

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None, "complete must consume the row"
        doc = session.get(Document, doc_id)
        assert doc is not None
        assert doc.file_size_bytes == len(data)


def test_session_survives_module_reload_and_second_process(client):
    """Create on process A; PUT + complete on a reloaded process B (same DB).

    An in-process dict is wiped by importlib.reload → PUT would 404.
    """
    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as client_b:
        put = client_b.put(
            f"/api/v1/uploads/{upload_id}",
            content=data,
            headers={"X-Workspace": "ws_db", "Content-Type": "application/pdf"},
        )
        assert put.status_code == 200, put.text
        done = client_b.post(
            f"/api/v1/uploads/{upload_id}/complete",
            headers={"X-Workspace": "ws_db"},
        )
        assert done.status_code == 202, done.text
        assert done.json()["processing_run_id"].startswith("run_")


def test_put_on_second_client_updates_shared_db_row(client):
    """size_bytes/sha256 written by replica B must be visible to any reader."""
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]
    data = (FIXTURES / "blank.pdf").read_bytes()

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as client_b:
        put = client_b.put(
            f"/api/v1/uploads/{upload_id}",
            content=data,
            headers={"X-Workspace": "ws_db", "Content-Type": "application/pdf"},
        )
        assert put.status_code == 200, put.text

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes == len(data)
        assert row.sha256 == put.json()["sha256"]


def test_workspace_mismatch_does_not_consume_db_row(client):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_owner")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_owner", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    wrong = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_intruder"},
    )
    assert wrong.status_code == 404, wrong.text

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None, "wrong-workspace complete must not delete the row"
        assert row.workspace_id == "ws_owner"
        assert row.size_bytes == len(data)

    # Owner can still complete after the failed attempt.
    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_owner"},
    )
    assert done.status_code == 202, done.text

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None


def test_expired_session_is_pruned_from_db_on_read(client):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    put = client.put(
        body["upload_url"],
        content=b"%PDF-1.4",
        headers={"X-Workspace": "ws_db", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 404, put.text
    assert put.json()["code"] == "NOT_FOUND"

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None, "expired row must be deleted"

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_db"},
    )
    assert done.status_code == 404, done.text


def test_double_complete_consumes_db_row_once(client):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_db", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    first = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_db"},
    )
    assert first.status_code == 202, first.text

    with get_session() as session:
        assert session.get(UploadSession, upload_id) is None

    second = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_db"},
    )
    assert second.status_code == 404, second.text
    assert second.json()["code"] == "NOT_FOUND"


def test_complete_without_put_keeps_null_size_discriminator(client):
    """size_bytes IS NULL is the 409 discriminator; row must stay until fix."""
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    body = _create(client, workspace="ws_db")
    upload_id = body["upload_id"]

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes is None

    done = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_db"},
    )
    assert done.status_code == 409, done.text

    # Failed complete must not consume the session.
    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes is None


def test_sessions_are_isolated_across_workspaces_in_db(client):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    a = _create(client, filename="a.pdf", workspace="ws_a")
    b = _create(client, filename="b.pdf", workspace="ws_b")
    assert a["upload_id"] != b["upload_id"]

    with get_session() as session:
        row_a = session.get(UploadSession, a["upload_id"])
        row_b = session.get(UploadSession, b["upload_id"])
        assert row_a is not None and row_b is not None
        assert row_a.workspace_id == "ws_a"
        assert row_b.workspace_id == "ws_b"
        assert row_a.filename == "a.pdf"
        assert row_b.filename == "b.pdf"

    # Cross-workspace PUT is 404 and does not clobber the other row.
    put = client.put(
        f"/api/v1/uploads/{a['upload_id']}",
        content=b"x",
        headers={"X-Workspace": "ws_b", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 404, put.text

    with get_session() as session:
        row_a = session.get(UploadSession, a["upload_id"])
        assert row_a is not None
        assert row_a.size_bytes is None
