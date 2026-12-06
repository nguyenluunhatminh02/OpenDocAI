"""Regression tests for P2-quota-orphan fix.

These tests verify that the quota check happens BEFORE promote (not after),
and that idempotency keys are properly released on quota failure. They would
FAIL if the fix were reverted to the old behavior where quota was checked
AFTER promote, leaving orphaned objects in validated/.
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
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    store = LocalObjectStore(get_settings().data_dir / "objects")
    root = store.root
    return [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]


def test_quota_failure_releases_idempotency_key_on_documents(client, monkeypatch):
    """Quota failure on POST /documents must release the idempotency key.

    If the fix is reverted (quota check AFTER promote), the idempotency key
    would not be released on quota failure, causing retries to get 409
    'idempotency_in_progress' instead of being able to retry.
    """
    data = (FIXTURES / "simple.pdf").read_bytes()

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Seed usage near quota
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_idem")
        session.add(
            Document(
                workspace_id=ws.id,
                display_name="seed.pdf",
                mime_type="application/pdf",
                file_size_bytes=900,
                sha256="a" * 64,
                status="uploaded",
            )
        )

    idem_key = "test-idem-key-12345"
    hdrs = {"X-Workspace": "ws_idem", "Idempotency-Key": idem_key}

    # First attempt: quota exceeded
    resp1 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=hdrs,
    )
    assert resp1.status_code == 507, resp1.text
    assert resp1.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

    # Retry with same idempotency key: should get 507 again (not 409)
    # If the fix is reverted, this would get 409 because the key was not released
    resp2 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=hdrs,
    )
    assert resp2.status_code == 507, f"Expected 507 on retry, got {resp2.status_code}: {resp2.text}"
    assert resp2.json()["code"] == "STORAGE_QUOTA_EXCEEDED"


def test_complete_upload_presigned_flow_quota_exceeded_no_orphan(client, monkeypatch):
    """Presigned flow (size_bytes=None) quota failure must not orphan objects.

    When bytes are uploaded directly to storage (presigned S3 path), size_bytes
    is None in the session. The quota check is skipped before promote and falls
    back to checking after promote. On quota failure, the promoted object must
    be deleted (compensation).
    """
    hdrs = {"X-Workspace": "ws_presign"}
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

    # Direct-to-storage write (no API PUT) — size_bytes stays None
    import opendoc_ai.api.app as api_app
    api_app._store().put(quarantine_key, data, content_type="application/pdf")

    from opendoc_ai.db.models import UploadSession
    from opendoc_ai.db.session import get_session

    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        assert row is not None
        assert row.size_bytes is None, "size_bytes should be None for presigned flow"

    # Set quota to force failure
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1")
    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Complete should fail with 507
    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 507, done.text
    assert done.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

    # No validated/ object should exist (compensation deleted it)
    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), f"Found orphaned validated objects: {keys}"

    # No Document row
    from sqlalchemy import func, select
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_presign")
        count = session.scalar(
            select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
        )
    assert count == 0


def test_quota_exact_boundary_succeeds(client, monkeypatch):
    """Upload should succeed when used + incoming == quota exactly.

    This tests the boundary condition: if the quota check uses >= instead of >,
    this test would fail.
    """
    data = (FIXTURES / "simple.pdf").read_bytes()

    # Set quota to exactly match seed + incoming
    seed_bytes = 900
    incoming_bytes = len(data)
    quota = seed_bytes + incoming_bytes

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", str(quota))
    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Seed usage
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_boundary")
        session.add(
            Document(
                workspace_id=ws.id,
                display_name="seed.pdf",
                mime_type="application/pdf",
                file_size_bytes=seed_bytes,
                sha256="a" * 64,
                status="uploaded",
            )
        )

    # Upload should succeed (exact boundary)
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_boundary"},
    )
    assert resp.status_code == 202, f"Expected 202 at exact boundary, got {resp.status_code}: {resp.text}"
    assert resp.json()["status"] == "queued"

    # Validated object should exist
    keys = _store_keys()
    assert any(k.startswith("validated/ws_boundary/") for k in keys), keys


def test_quota_one_over_boundary_fails(client, monkeypatch):
    """Upload should fail when used + incoming == quota + 1.

    This tests that the quota check is strict: one byte over the limit fails.
    """
    data = (FIXTURES / "simple.pdf").read_bytes()

    # Set quota to one byte less than seed + incoming
    seed_bytes = 900
    incoming_bytes = len(data)
    quota = seed_bytes + incoming_bytes - 1

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", str(quota))
    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Seed usage
    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_over")
        session.add(
            Document(
                workspace_id=ws.id,
                display_name="seed.pdf",
                mime_type="application/pdf",
                file_size_bytes=seed_bytes,
                sha256="a" * 64,
                status="uploaded",
            )
        )

    # Upload should fail (one byte over)
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_over"},
    )
    assert resp.status_code == 507, resp.text
    assert resp.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

    # No validated/ object should exist
    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys
