"""Tests for GET /api/v1/runs/{run_id}/pages/{page_number}/image.

Covers:
- run_pipeline(settings render_page_images=True) produces/persists the
  ``page_image_p0001`` PNG artifact,
- the endpoint returns that PNG when the object exists (workspace-scoped),
- 404 when the page image is missing or the run belongs to another workspace.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.delenv("OPENDOC_RENDER_PAGE_IMAGES", raising=False)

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


def _upload(client, name: str, workspace: str = "default"):
    data = (FIXTURES / name).read_bytes()
    return client.post(
        "/api/v1/documents",
        files={"file": (name, data, "application/pdf")},
        headers={"X-Workspace": workspace},
    )


def _drain_worker(max_jobs: int = 5):
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.workers.worker import process_one

    store = LocalObjectStore(get_settings().data_dir / "objects")
    for _ in range(max_jobs):
        if not process_one(store):
            break
    return store


def test_run_pipeline_persists_page_image_artifact(tmp_path):
    """run_pipeline(render_page_images=True) yields a page_image_p0001 PNG."""
    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(enable_ocr=False, data_dir=tmp_path, render_page_images=True)
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_page_img",
        processing_run_id="run_page_img",
        settings=settings,
    )
    assert "page_image_p0001" in result.artifacts
    png = result.artifacts["page_image_p0001"]
    assert png.startswith(PNG_MAGIC)
    page = result.document.pages[0]
    assert page.rendered_image_key is not None
    assert page.rendered_image_key.endswith("page_image_p0001")


def test_page_image_endpoint_returns_png(client):
    """Endpoint serves the stored PNG for page 1 when the artifact exists."""
    resp = _upload(client, "simple.pdf")
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["processing_run_id"]
    store = _drain_worker()

    # Persist a page image the way the worker would (store key convention).
    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(
        enable_ocr=False,
        data_dir=Path(store.root).parent,
        render_page_images=True,
    )
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_e2e",
        processing_run_id=run_id,
        settings=settings,
    )
    png = result.artifacts["page_image_p0001"]
    key = f"runs/{run_id}/page_image_p0001"
    store.put(key, png, content_type="image/png")

    img = client.get(f"/api/v1/runs/{run_id}/pages/1/image")
    assert img.status_code == 200, img.text
    assert img.headers["content-type"].startswith("image/png")
    assert img.content.startswith(PNG_MAGIC)
    assert img.content == png


def test_page_image_endpoint_404_when_missing(client):
    """No page_image artifact -> 404 (run succeeded but images were not rendered)."""
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    _drain_worker()

    # Default settings have render_page_images=False, so no page image exists.
    img = client.get(f"/api/v1/runs/{run_id}/pages/1/image")
    assert img.status_code == 404
    body = img.json()
    assert body["code"] == "PAGE_IMAGE_NOT_FOUND"
    assert body["message"] == "page_image_not_found"


def test_page_image_endpoint_404_unknown_page(client):
    """Page 99 has no artifact even when page 1 does."""
    resp = _upload(client, "simple.pdf")
    run_id = resp.json()["processing_run_id"]
    store = _drain_worker()

    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(
        enable_ocr=False,
        data_dir=Path(store.root).parent,
        render_page_images=True,
    )
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_e2e2",
        processing_run_id=run_id,
        settings=settings,
    )
    store.put(
        f"runs/{run_id}/page_image_p0001",
        result.artifacts["page_image_p0001"],
        content_type="image/png",
    )

    assert client.get(f"/api/v1/runs/{run_id}/pages/1/image").status_code == 200
    missing = client.get(f"/api/v1/runs/{run_id}/pages/99/image")
    assert missing.status_code == 404
    assert missing.json()["code"] == "PAGE_IMAGE_NOT_FOUND"


def test_page_image_endpoint_workspace_scoped(client):
    """Wrong X-Workspace -> 404 even when the object exists for the real owner."""
    resp = _upload(client, "simple.pdf", workspace="ws_a")
    run_id = resp.json()["processing_run_id"]
    store = _drain_worker()

    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(
        enable_ocr=False,
        data_dir=Path(store.root).parent,
        render_page_images=True,
    )
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_ws",
        processing_run_id=run_id,
        settings=settings,
    )
    store.put(
        f"runs/{run_id}/page_image_p0001",
        result.artifacts["page_image_p0001"],
        content_type="image/png",
    )

    # Owner workspace can fetch it.
    ok = client.get(
        f"/api/v1/runs/{run_id}/pages/1/image",
        headers={"X-Workspace": "ws_a"},
    )
    assert ok.status_code == 200
    assert ok.content.startswith(PNG_MAGIC)

    # Different workspace -> run not found (404), never leaks the image.
    other = client.get(
        f"/api/v1/runs/{run_id}/pages/1/image",
        headers={"X-Workspace": "ws_b"},
    )
    assert other.status_code == 404
    assert other.json()["code"] == "RUN_NOT_FOUND"


def test_page_image_endpoint_unknown_run(client):
    img = client.get("/api/v1/runs/run_does_not_exist/pages/1/image")
    assert img.status_code == 404
    assert img.json()["code"] == "RUN_NOT_FOUND"
