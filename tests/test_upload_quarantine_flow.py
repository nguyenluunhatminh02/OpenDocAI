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
