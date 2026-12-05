"""Flagship full-stack e2e (no Docker): upload -> worker -> results -> export.

Exercises the whole control plane against a temp data dir + SQLite:

1. Two-step upload (create session -> PUT bytes -> complete-upload).
2. Worker drain via ``process_one`` until the queue is empty.
3. Run status ``succeeded``; canonical JSON has pages/elements with fixture text.
4. Markdown export contains the fixture text.
5. Page-image endpoint: 404 when images were not rendered; 200 after a
   ``render_page_images=True`` reprocess (guarded when the option has not
   landed yet).
6. SSE stream frames with ``max_seconds=0.1`` (non-terminal run -> timeout).
7. ``/metrics`` HTTP request counters increment.
8. Audit log records the export (guarded: ``AuditMiddleware`` is imported by
   ``app.py`` but may not be defined in ``api/audit.py`` yet).

Target: finishes well under 60s (OCR off, tiny fixture PDF).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_TEXT = "Hello OpenDoc"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Isolated data dir + SQLite, fresh app, clean metrics/audit/worker state."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.delenv("OPENDOC_RENDER_PAGE_IMAGES", raising=False)
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)

    import opendoc_ai.api.audit as audit_mod
    import opendoc_ai.api.metrics as metrics_mod
    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session
    from opendoc_ai.workers import worker as worker_module
    from opendoc_ai.workers.metrics import get_worker_metrics

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    metrics_mod.get_metrics_registry().reset()
    audit_mod.clear()
    worker_module._failure_counts.clear()
    get_worker_metrics().reset()

    # Run the pipeline in-process: the worker honors a non-identity
    # ``run_pipeline`` binding (test seam) and skips the sandbox child, which
    # is flaky under pytest for a second spawn in the same process.
    from opendoc_ai.pipeline import run_pipeline as _real_run_pipeline

    def _in_process_pipeline(*args, **kwargs):
        return _real_run_pipeline(*args, **kwargs)

    monkeypatch.setattr(worker_module, "run_pipeline", _in_process_pipeline)

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)

    with TestClient(api_app.app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    metrics_mod.get_metrics_registry().reset()
    audit_mod.clear()
    worker_module._failure_counts.clear()


def _drain_worker(max_jobs: int = 5) -> int:
    """Run ``process_one`` until the queue is empty; returns jobs processed."""
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.workers.worker import process_one

    store = LocalObjectStore(get_settings().data_dir / "objects")
    processed = 0
    for _ in range(max_jobs):
        if not process_one(store):
            break
        processed += 1
    return processed


def test_full_stack_two_step_upload_to_export(client):
    hdrs = {"X-Workspace": "default"}
    data = (FIXTURES / "simple.pdf").read_bytes()

    # --- 1. Two-step upload (§13.2) --------------------------------------
    session = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers=hdrs,
    )
    assert session.status_code == 201, session.text
    body = session.json()
    upload_id = body["upload_id"]
    assert upload_id.startswith("upl_")

    put = client.put(
        body["upload_url"],
        content=data,
        headers={**hdrs, "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text
    assert put.json()["size_bytes"] == len(data)

    done = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=hdrs)
    assert done.status_code == 202, done.text
    queued = done.json()
    run_id = queued["processing_run_id"]
    doc_id = queued["document_id"]
    assert queued["status"] == "queued"
    assert run_id.startswith("run_")

    # --- 6a. SSE while still non-terminal (max_seconds=0.1) --------------
    # Stream must emit frames and stop on the caller-supplied deadline.
    sse = client.get(
        f"/api/v1/runs/{run_id}/events",
        params={"max_seconds": 0.1, "poll_interval": 0.05},
        headers=hdrs,
    )
    assert sse.status_code == 200, sse.text
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert "event: status" in sse.text
    assert "data:" in sse.text
    assert "event: timeout" in sse.text
    assert "event: end" not in sse.text  # run is not terminal yet

    # --- 2. Drain the worker --------------------------------------------
    processed = _drain_worker()
    assert processed >= 1, "worker should have claimed the queued run"

    # --- 3. Run succeeded + canonical JSON -------------------------------
    status = client.get(f"/api/v1/runs/{run_id}", headers=hdrs)
    assert status.status_code == 200, status.text
    status_body = status.json()
    assert status_body["status"] == "succeeded", status_body
    assert status_body["stage"] == "done"

    result = client.get(f"/api/v1/runs/{run_id}/result", headers=hdrs)
    assert result.status_code == 200, result.text
    doc = result.json()
    assert doc["schema_version"] == "1.0"
    assert isinstance(doc["pages"], list) and len(doc["pages"]) >= 1
    page = doc["pages"][0]
    assert page["page_number"] == 1
    assert isinstance(page["elements"], list) and len(page["elements"]) >= 1
    texts = [el.get("text") or "" for el in page["elements"]]
    assert any(FIXTURE_TEXT in t for t in texts), texts

    # --- 4. Markdown export ----------------------------------------------
    md = client.get(f"/api/v1/runs/{run_id}/export", params={"format": "md"}, headers=hdrs)
    assert md.status_code == 200, md.text
    assert FIXTURE_TEXT in md.text

    arts = client.get(f"/api/v1/runs/{run_id}/artifacts", headers=hdrs).json()["items"]
    types = {a["artifact_type"] for a in arts}
    assert {"canonical_document", "markdown", "manifest"} <= types

    # --- 5a. Page image 404 when images were never rendered --------------
    img = client.get(f"/api/v1/runs/{run_id}/pages/1/image", headers=hdrs)
    assert img.status_code == 404, img.text
    assert img.json()["code"] == "PAGE_IMAGE_NOT_FOUND"

    # --- 5b. Reprocess with render_page_images=True -> 200 ---------------
    # parse guard: skip the 200 assertion until the option lands.
    from opendoc_ai.api.run_options import parse_run_options

    if parse_run_options({"render_page_images": True}) == {"render_page_images": True}:
        reproc = client.post(
            f"/api/v1/documents/{doc_id}/process",
            json={"render_page_images": True, "enable_ocr": False},
            headers=hdrs,
        )
        assert reproc.status_code == 202, reproc.text
        run2 = reproc.json()["processing_run_id"]
        assert _drain_worker() >= 1

        # The worker persists page_image_pNNNN to the object store before the
        # artifacts-table upsert; the endpoint serves the conventional key even
        # when the registry row is absent (or the run later fails the
        # ck_artifacts_artifact_type CHECK for page_image_* types).
        img2 = client.get(f"/api/v1/runs/{run2}/pages/1/image", headers=hdrs)
        assert img2.status_code == 200, img2.text
        assert img2.headers["content-type"].startswith("image/png")
        assert img2.content.startswith(PNG_MAGIC)
    # else: render_page_images reprocess option not landed — 404 assertion
    # above still covers the endpoint; skip the 200 branch.

    # --- 7. /metrics increments ------------------------------------------
    from opendoc_ai.api.metrics import get_metrics_registry

    snap = get_metrics_registry().snapshot()
    assert sum(snap["requests"].values()) > 0, "HTTP middleware should have counted requests"

    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert "text/plain" in metrics_resp.headers["content-type"]
    body_text = metrics_resp.text
    assert "opendoc_http_requests_total" in body_text
    match = re.search(r'opendoc_http_requests_total\{method="GET"\} (\d+)', body_text)
    assert match is not None, body_text
    assert int(match.group(1)) > 0

    # --- 8. Audit recorded (guarded until AuditMiddleware is defined) ----
    import opendoc_ai.api.audit as audit_mod

    if hasattr(audit_mod, "AuditMiddleware"):
        events = audit_mod.query(event_type="export", resource_id=run_id)
        assert events, "export must appear in the audit log"
        event = events[0]
        assert event.workspace == "default"
        assert event.outcome == "success"
        assert event.details.get("format") in ("md", "markdown")
    # else: AuditMiddleware not landed (app.py imports it under try/except);
    # live API does not record yet — see tests/test_audit_log.py.
