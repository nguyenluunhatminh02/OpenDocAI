"""Upload goes through quarantine/ then is promoted to validated/ (§13.2)."""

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


def _store():
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    return LocalObjectStore(get_settings().data_dir / "objects")


def test_upload_promotes_to_validated_and_clears_quarantine(client):
    data = (FIXTURES / "simple.pdf").read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_q"},
    )
    assert resp.status_code == 202, resp.text

    store = _store()
    root = store.root if hasattr(store, "root") else None
    keys = sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file())
    assert any(k.startswith("validated/ws_q/") for k in keys), keys
    assert not any(k.startswith("quarantine/") for k in keys), keys


def test_invalid_upload_never_reaches_validated(client):
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("fake.pdf", b"not a pdf at all", "application/pdf")},
        headers={"X-Workspace": "ws_q"},
    )
    assert resp.status_code in (415, 422), resp.text

    store = _store()
    root = store.root if hasattr(store, "root") else None
    keys = [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]
    assert not any(k.startswith("validated/") for k in keys), keys
    # Invalid object is deleted from quarantine on failure.
    assert not any(k.startswith("quarantine/") for k in keys), keys


def _store_keys() -> list[str]:
    store = _store()
    root = store.root
    return [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]


def test_upload_document_quota_exceeded_leaves_no_orphan(client, monkeypatch):
    """507 quota failure must not promote into validated/ nor create a Document."""
    data = (FIXTURES / "simple.pdf").read_bytes()

    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    # Seed usage near quota so incoming bytes bust it.
    from sqlalchemy import func, select

    from opendoc_ai.db import get_session
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with get_session() as session:
        ws = ensure_workspace(session, "ws_q")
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

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_q"},
    )
    assert resp.status_code == 507, resp.text
    body = resp.json()
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert body["details"]["incoming_bytes"] == len(data)

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    with get_session() as session:
        ws = ensure_workspace(session, "ws_q")
        count = session.scalar(
            select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
        )
    assert count == 1  # only the seed row — no new Document


def test_upload_document_db_failure_after_promote_deletes_validated(client, monkeypatch):
    """If the DB commit fails after promote, the promoted object is deleted."""
    import opendoc_ai.api.app as api_app

    real_get_session = api_app.get_session
    calls = {"n": 0}

    def flaky_get_session():
        calls["n"] += 1
        # 1 = quota pre-check, 2 = post-promote DB insert.
        if calls["n"] >= 2:
            raise RuntimeError("simulated commit failure")
        return real_get_session()

    monkeypatch.setattr(api_app, "get_session", flaky_get_session)

    data = (FIXTURES / "simple.pdf").read_bytes()
    with pytest.raises(RuntimeError):
        client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
            headers={"X-Workspace": "ws_q"},
        )

    keys = _store_keys()
    assert not any(k.startswith("validated/") for k in keys), keys

    # No Document row committed (use the real session factory).
    from sqlalchemy import func, select

    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    with real_get_session() as session:
        ws = ensure_workspace(session, "ws_q")
        count = session.scalar(
            select(func.count()).select_from(Document).where(Document.workspace_id == ws.id)
        )
    assert count == 0
