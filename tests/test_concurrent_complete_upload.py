"""Concurrent complete-upload must produce exactly one 202; the other 404.

Regression: before the fix, two concurrent POSTs to
``/api/v1/uploads/{id}/complete`` could both promote the quarantine object
and each insert a Document row (race between SELECT + INSERT). The fix
claims the session row with a single DELETE at the start of complete_upload
so only one caller wins.
"""

from __future__ import annotations

import importlib
import threading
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


def _create(client, *, filename="simple.pdf", workspace="ws_conc"):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers={"X-Workspace": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_concurrent_complete_exactly_one_202(client):
    """Two concurrent complete calls: one 202, the other 404. No double rows."""
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.session import get_session

    body = _create(client)
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()

    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_conc", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    results: list[tuple[int, dict | None]] = []
    barrier = threading.Barrier(2)

    def _complete():
        # Each thread gets its own TestClient to simulate separate replicas.
        import opendoc_ai.api.app as api_app
        with TestClient(api_app.app) as c2:
            barrier.wait()
            r = c2.post(
                f"/api/v1/uploads/{upload_id}/complete",
                headers={"X-Workspace": "ws_conc"},
            )
            try:
                payload = r.json()
            except Exception:
                payload = None
            results.append((r.status_code, payload))

    t1 = threading.Thread(target=_complete)
    t2 = threading.Thread(target=_complete)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    statuses = sorted(s for s, _ in results)
    assert statuses == [202, 404], f"expected [202, 404], got {statuses}"

    # Exactly one Document row, not two.
    with get_session() as session:
        docs = (
            session.query(Document)
            .filter(Document.display_name == "simple.pdf")
            .all()
        )
    assert len(docs) == 1, f"expected 1 Document row, got {len(docs)}"


def test_sequential_double_complete_second_is_404(client):
    """Sanity: a sequential second complete after a successful first is 404."""
    body = _create(client, workspace="ws_seq")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_seq", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text

    first = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_seq"},
    )
    assert first.status_code == 202, first.text

    second = client.post(
        f"/api/v1/uploads/{upload_id}/complete",
        headers={"X-Workspace": "ws_seq"},
    )
    assert second.status_code == 404, second.text


def test_move_object_delete_first_claim(tmp_path):
    """move_object deletes source before putting destination.

    A concurrent second move_object on the same source must see OBJECT_NOT_FOUND
    (source already gone), not silently produce two destinations.
    """
    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.storage.quarantine import QuarantineError, move_object

    store = LocalObjectStore(tmp_path / "store")
    src = "quarantine/ws/up/file.txt"
    store.put(src, b"payload")

    # First move succeeds.
    move_object(store, src, "validated/ws/doc/v1/source.txt")

    # Second move on the same source must raise OBJECT_NOT_FOUND.
    with pytest.raises(QuarantineError) as exc:
        move_object(store, src, "validated/ws/doc/v2/source.txt")
    assert exc.value.code == "OBJECT_NOT_FOUND"

    # Only one destination exists.
    assert store.exists("validated/ws/doc/v1/source.txt")
    assert not store.exists("validated/ws/doc/v2/source.txt")
    assert not store.exists(src)
