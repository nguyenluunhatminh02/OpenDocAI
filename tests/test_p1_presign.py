"""P1-presign: complete-upload must accept out-of-band (direct-to-storage) bytes.

The presigned flow lets the browser PUT bytes straight to the object store,
so the upload session's ``size_bytes`` stays ``None`` and the API's
``put_upload_bytes`` never runs. ``complete_upload`` must:

1. accept the session when the quarantine object already exists (202 + run)
   and record the promoted size on the Document;
2. still 409 when neither bytes nor object exist (gate not just deleted);
3. enforce quota from the *promoted* object size — not from the NULL session
   size (which would quota-check 0 bytes and wave the upload through);
4. leave no orphan in ``validated/`` and no Document when quota rejects;
5. run content validation on out-of-band bytes (415/422, not bypassed);
6. docs/guides/storage.md must document the bucket-CORS requirement for
   browser PUTs to the presigned URL.

Reverting the fix (unconditional ``size_bytes is None → 409`` gate + quota
from session size) makes tests 1, 3, 4, 5, and 6 fail.
"""

from __future__ import annotations

import hashlib
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
STORAGE_GUIDE = REPO_ROOT / "docs" / "guides" / "storage.md"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    # Ambient quota must not leak into the non-quota tests below.
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)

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


def _create_session(client, *, filename: str = "simple.pdf", workspace: str = "ws_presign"):
    hdrs = {"X-Workspace": workspace}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["upload_id"].startswith("upl_")
    assert body["quarantine_key"].startswith(f"quarantine/{workspace}/")
    return hdrs, body


def _put_out_of_band(quarantine_key: str, data: bytes) -> None:
    """Simulate the browser PUT-ing directly to the presigned storage URL.

    The bytes land in the store without ever hitting
    ``PUT /api/v1/uploads/{id}``, so the session's ``size_bytes`` stays None.
    """

    import opendoc_ai.api.app as api_app

    api_app._store().put(quarantine_key, data, content_type="application/pdf")


def _session_row(upload_id: str):
    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        return session.get(UploadSession, upload_id)


def _store_keys() -> list[str]:
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    store = LocalObjectStore(get_settings().data_dir / "objects")
    root = store.root
    return [
        str(p.relative_to(root)).replace("\\", "/")
        for p in root.rglob("*")
        if p.is_file()
    ]


def _document_count(workspace: str) -> int:
    from sqlalchemy import func, select

    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        return int(
            session.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.workspace_id == ws.id)
            )
            or 0
        )


# ---------------------------------------------------------------------------
# 1. Out-of-band complete succeeds (the core gate fix)
# ---------------------------------------------------------------------------


def test_complete_succeeds_when_bytes_uploaded_out_of_band(client):
    """Presigned path: object exists, session size_bytes is None → 202.

    Reverting the gate to an unconditional ``size_bytes is None → 409``
    makes this fail with 409 instead of 202.
    """

    hdrs, body = _create_session(client)
    upload_id = body["upload_id"]
    quarantine_key = body["quarantine_key"]

    data = (FIXTURES / "simple.pdf").read_bytes()
    _put_out_of_band(quarantine_key, data)

    row = _session_row(upload_id)
    assert row is not None
    assert row.size_bytes is None, "out-of-band PUT must not set session size"

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 202, done.text
    payload = done.json()
    assert payload["processing_run_id"].startswith("run_")
    assert payload["status"] == "queued"
    assert payload["document_id"].startswith("doc_")

    from opendoc_ai.db.models import Document, UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        doc = session.get(Document, payload["document_id"])
        assert doc is not None
        # Promoted size (actual bytes), not 0 / not NULL-coerced session size.
        assert doc.file_size_bytes == len(data)
        assert doc.sha256 == hashlib.sha256(data).hexdigest()
        # Session consumed: a second complete 404s.
        assert session.get(UploadSession, upload_id) is None

    again = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert again.status_code == 404

    # promote moved quarantine/ → validated/; nothing left behind.
    keys = _store_keys()
    assert not any(k.startswith("quarantine/") for k in keys), keys
    assert any(k.startswith("validated/") for k in keys), keys


# ---------------------------------------------------------------------------
# 2. Gate still 409s when nothing was uploaded (not just deleted)
# ---------------------------------------------------------------------------


def test_complete_without_bytes_or_object_is_still_409(client):
    """No API PUT and no out-of-band object → 409, never a phantom 202."""

    hdrs, body = _create_session(client, filename="ghost.pdf")
    done = client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=hdrs)
    assert done.status_code == 409
    # Error envelope (not FastAPI's default {"detail": ...} shape).
    payload = done.json()
    assert payload["message"] == "upload_bytes_missing"
    assert payload["code"] == "CONFLICT"

    # Nothing was promoted or recorded.
    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count("ws_presign") == 0


# ---------------------------------------------------------------------------
# 3+4. Quota on the presigned path uses promoted.size_bytes (not 0)
# ---------------------------------------------------------------------------


def test_complete_presigned_quota_uses_promoted_size(client, monkeypatch):
    """Quota check on the out-of-band path must count the real byte count.

    Session ``size_bytes`` is None here. Reverting the quota argument to
    ``int(session_size_bytes or 0)`` would quota-check 0 bytes, pass, and
    return 202 — this test then fails expecting 507. Reverting the gate
    fails earlier with 409.
    """

    hdrs, body = _create_session(client, filename="big.pdf", workspace="ws_presign_quota")
    upload_id = body["upload_id"]
    quarantine_key = body["quarantine_key"]

    data = (FIXTURES / "simple.pdf").read_bytes()
    assert len(data) > 1  # quota below forces a reject once real size is used
    _put_out_of_band(quarantine_key, data)

    row = _session_row(upload_id)
    assert row is not None
    assert row.size_bytes is None

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 507, done.text
    payload = done.json()
    assert payload["code"] == "STORAGE_QUOTA_EXCEEDED"
    # incoming_bytes must be the promoted size, not the NULL session size (0).
    assert payload["details"]["incoming_bytes"] == len(data)
    assert payload["details"]["quota_bytes"] == 1

    # No orphan object in validated/ (compensating delete after promote).
    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    # No Document row either.
    assert _document_count("ws_presign_quota") == 0


def test_complete_presigned_under_quota_records_full_size(client, monkeypatch):
    """With headroom, the presigned complete promotes and records real size.

    Guards the same quota argument from the other side: a 0-byte quota check
    would also pass here, but the Document size assertion plus the 507 test
    above pin the promoted-size accounting.
    """

    hdrs, body = _create_session(client, filename="ok.pdf", workspace="ws_presign_ok")
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()
    _put_out_of_band(body["quarantine_key"], data)

    # Quota larger than the file: must succeed, not spuriously 507.
    monkeypatch.setenv(
        "OPENDOC_QUOTA_BYTES_PER_WORKSPACE", str(len(data) + 1024)
    )
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 202, done.text

    from opendoc_ai.db.models import Document
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        doc = session.get(Document, done.json()["document_id"])
        assert doc is not None
        assert doc.file_size_bytes == len(data)


# ---------------------------------------------------------------------------
# 5. Validation still runs on out-of-band bytes (gate falls through, not skips)
# ---------------------------------------------------------------------------


def test_complete_rejects_invalid_out_of_band_bytes(client):
    """Garbage written straight to quarantine is still validated on complete.

    Reverting the gate yields 409 (never reaches promote/validation) —
    this asserts 415/422 so the presigned path cannot bypass content checks.
    """

    hdrs, body = _create_session(client, filename="fake.pdf", workspace="ws_presign_bad")
    upload_id = body["upload_id"]
    _put_out_of_band(body["quarantine_key"], b"not a pdf")

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code in (415, 422), done.text
    assert done.status_code != 409

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count("ws_presign_bad") == 0


# ---------------------------------------------------------------------------
# 6. Docs: bucket CORS requirement for browser PUTs to the presigned URL
# ---------------------------------------------------------------------------


def test_storage_guide_documents_presigned_bucket_cors():
    """storage.md §4 must document bucket CORS for presigned browser PUTs.

    Reverting the docs half of the fix drops the sentence and fails here.
    """

    if not STORAGE_GUIDE.exists():
        pytest.skip(f"missing guide: {STORAGE_GUIDE}")
    text = STORAGE_GUIDE.read_text(encoding="utf-8")

    assert "Bucket CORS" in text, "storage.md must call out bucket CORS"
    assert "AllowedHeaders" in text, "CORS AllowedHeaders guidance required"
    assert "ExposeHeaders" in text, "CORS ExposeHeaders guidance required"
    assert "ETag" in text, "ETag exposure required for client-side verification"
