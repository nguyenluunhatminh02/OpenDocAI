"""P2-quota-orphan: quota/DB failures must never orphan objects in validated/.

Regression coverage for the upload paths in ``opendoc_ai.api.app``:

* ``POST /api/v1/documents`` — the workspace storage quota is enforced
  BEFORE ``promote_from_quarantine``, so a 507 leaves the bytes in
  quarantine/ staging, promotes nothing and creates no Document row. The
  Idempotency-Key reservation is released so a retry is re-evaluated.
* ``POST /api/v1/uploads/{upload_id}/complete`` — same guarantee using the
  size recorded by PUT; for the presigned path (``size_bytes is None``) the
  quota is checked after promote and the promoted object is deleted before
  the 507 is returned.
* Both endpoints delete the promoted object when the post-promote DB write
  fails, so a crash cannot leave an orphan in validated/ with no Document row.
"""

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
    # Ambient settings must not leak into these tests.
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_RPM", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_ENABLED", raising=False)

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


def _store_keys() -> list[str]:
    """All object keys currently in the local store (fresh tmp_path per test)."""
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    store = LocalObjectStore(get_settings().data_dir / "objects")
    root = store.root
    if not root.exists():
        return []
    return [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]


def _document_count(workspace: str) -> int:
    """Count Document rows for a workspace via the REAL session factory."""
    from sqlalchemy import func, select

    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        return (
            session.scalar(
                select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
            )
            or 0
        )


def _seed_document(workspace: str, size_bytes: int) -> None:
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                workspace_id=ws.id,
                display_name="seed.pdf",
                mime_type="application/pdf",
                file_size_bytes=size_bytes,
                sha256="a" * 64,
                status="uploaded",
            )
        )


def _set_quota(monkeypatch, value: str) -> None:
    import opendoc_ai.config as config

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", value)
    config.get_settings.cache_clear()


def _seeded_session(client, workspace: str, filename: str = "simple.pdf"):
    """Create an upload session and PUT simple.pdf bytes through the API."""
    hdrs = {"X-Workspace": workspace}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": filename, "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    data = (FIXTURES / "simple.pdf").read_bytes()
    put = client.put(
        body["upload_url"],
        content=data,
        headers={**hdrs, "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text
    assert put.json()["size_bytes"] == len(data)
    return hdrs, body["upload_id"], data


# ---------------------------------------------------------------------------
# POST /api/v1/documents (one-shot upload)
# ---------------------------------------------------------------------------


def test_upload_document_quota_exceeded_leaves_no_orphan(client, monkeypatch):
    """507 before promote: bytes stay in quarantine/, no validated/, no Document."""
    data = (FIXTURES / "simple.pdf").read_bytes()
    workspace = "ws_orphan_q"

    _set_quota(monkeypatch, "1000")
    # Seed usage near quota (900 + len(simple.pdf) > 1000) so incoming busts it.
    _seed_document(workspace, 900)

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": workspace},
    )
    assert resp.status_code == 507, resp.text
    body = resp.json()
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert body["details"]["incoming_bytes"] == len(data)

    keys = _store_keys()
    # Quota gate runs BEFORE promote: staging object remains, nothing promoted.
    assert any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys

    # Only the seed row — the upload created no Document.
    assert _document_count(workspace) == 1


def test_upload_document_db_failure_after_promote_cleans_validated(client, monkeypatch):
    """Post-promote DB failure must delete the promoted object before re-raising."""
    import opendoc_ai.api.app as api_app

    real_get_session = api_app.get_session
    calls = {"n": 0}

    def flaky_get_session():
        calls["n"] += 1
        # 1 = quota pre-check, 2 = post-promote DB write.
        if calls["n"] >= 2:
            raise RuntimeError("simulated post-promote DB failure")
        return real_get_session()

    monkeypatch.setattr(api_app, "get_session", flaky_get_session)

    data = (FIXTURES / "simple.pdf").read_bytes()
    workspace = "ws_orphan_db"
    with pytest.raises(RuntimeError):
        client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-Workspace": workspace},
        )

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    # Real session factory (api_app.get_session is patched during the request).
    assert _document_count(workspace) == 0


def test_upload_document_quota_507_releases_idempotency_key(client, monkeypatch):
    """A 507 must release the Idempotency-Key reservation so a retry is allowed."""
    workspace = "ws_orphan_idem"
    data = (FIXTURES / "simple.pdf").read_bytes()

    _set_quota(monkeypatch, "1")

    headers = {"X-Workspace": workspace, "Idempotency-Key": "quota-orphan-key"}
    first = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=headers,
    )
    assert first.status_code == 507, first.text
    assert first.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

    # If the reservation were NOT released, this retry would be rejected as
    # in-flight (409 idempotency_in_progress) instead of re-evaluated.
    second = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=headers,
    )
    assert second.status_code == 507, second.text
    assert second.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count(workspace) == 0


# ---------------------------------------------------------------------------
# POST /api/v1/uploads/{upload_id}/complete (two-step upload)
# ---------------------------------------------------------------------------


def test_complete_upload_quota_exceeded_leaves_no_orphan(client, monkeypatch):
    """507 on /complete with known size: no promote, no Document."""
    workspace = "ws_orphan_cq"
    hdrs, upload_id, data = _seeded_session(client, workspace)

    _set_quota(monkeypatch, "1")

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 507, done.text
    body = done.json()
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert body["details"]["incoming_bytes"] == len(data)

    keys = _store_keys()
    # Quota pre-check runs BEFORE promote: bytes still in quarantine/.
    assert any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count(workspace) == 0


def test_complete_upload_db_failure_after_promote_cleans_validated(client, monkeypatch):
    """Post-promote DB failure on /complete must delete the promoted object."""
    workspace = "ws_orphan_cd"
    hdrs, upload_id, _data = _seeded_session(client, workspace)

    import opendoc_ai.api.app as api_app

    real_get_session = api_app.get_session
    calls = {"n": 0}

    def flaky_get_session():
        calls["n"] += 1
        # 1 = _load_upload_session, 2 = quota pre-check, 3 = post-promote DB write.
        if calls["n"] >= 3:
            raise RuntimeError("simulated post-promote DB failure")
        return real_get_session()

    monkeypatch.setattr(api_app, "get_session", flaky_get_session)

    with pytest.raises(RuntimeError):
        client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count(workspace) == 0


def test_complete_upload_presigned_quota_fallback_deletes_promoted(client, monkeypatch):
    """size_bytes None (direct-to-S3) path: 507 after promote must delete it."""
    workspace = "ws_orphan_pre"
    hdrs = {"X-Workspace": workspace}
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    upload_id = body["upload_id"]
    data = (FIXTURES / "simple.pdf").read_bytes()

    # Bytes land in storage WITHOUT the API PUT → session.size_bytes stays None.
    import opendoc_ai.api.app as api_app

    api_app._store().put(body["quarantine_key"], data, content_type="application/pdf")

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes is None

    _set_quota(monkeypatch, "1")

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 507, done.text
    done_body = done.json()
    assert done_body["code"] == "STORAGE_QUOTA_EXCEEDED"
    # Fallback uses promoted.size_bytes, which equals the bytes written.
    assert done_body["details"]["incoming_bytes"] == len(data)

    keys = _store_keys()
    # Promote consumed quarantine/; compensation deleted the promoted object.
    assert not any(k.startswith("validated/") for k in keys), keys
    assert _document_count(workspace) == 0
