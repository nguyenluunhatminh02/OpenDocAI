"""Depth tests for the soft-delete 410 GONE contract.

Complements ``test_soft_deleted_doc_content.py`` (happy-path 410s) and
``test_api_completion.py`` (document 404s after delete) with edge cases:

- empty / missing path inputs
- Vietnamese unicode (NFC + NFD) display names and run ids
- boundary page numbers and export formats
- feature-flag-off path (``OPENDOC_LLM_PROVIDER`` unset — the default)
- exact production error envelope shape for every 410
"""

from __future__ import annotations

import importlib
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"

ERROR_ENVELOPE_KEYS = {"code", "message", "request_id", "details"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    # Feature-flag off: no LLM provider configured (the production default).
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)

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


def _upload(client, name: str = "simple.pdf", workspace: str = "ws_depth", filename: str | None = None):
    data = (FIXTURES / name).read_bytes()
    upload_name = filename or name
    return client.post(
        "/api/v1/documents",
        files={"file": (upload_name, data, "application/pdf")},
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


def _upload_process_delete(client, workspace: str = "ws_depth", filename: str | None = None):
    """Upload, process to completion, soft-delete. Returns (run_id, doc_id)."""
    resp = _upload(client, workspace=workspace, filename=filename)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    run_id = body["processing_run_id"]
    doc_id = body["document_id"]
    _drain_worker()

    ok = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": workspace})
    assert ok.status_code == 200, ok.text

    dele = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": workspace})
    assert dele.status_code == 200, dele.text
    return run_id, doc_id


def _assert_gone_envelope(resp, *, request_id: str | None = None):
    """Exact production error envelope for a 410 GONE."""
    assert resp.status_code == 410, resp.text
    body = resp.json()
    assert set(body) == ERROR_ENVELOPE_KEYS, sorted(body)
    assert body["code"] == "DOCUMENT_DELETED"
    assert body["message"] == "document_deleted"
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["details"], dict)
    if request_id is not None:
        assert body["request_id"] == request_id
    return body


def _seed_soft_deleted_run(
    *,
    run_id: str,
    doc_id: str,
    workspace: str = "ws_depth",
    display_name: str = "seed.pdf",
    status: str = "succeeded",
    result_key: str | None = None,
    deleted: bool = True,
):
    """Seed document/version/run rows directly (no pipeline)."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=display_name,
                mime_type="application/pdf",
                file_size_bytes=1024,
                sha256="0" * 64,
                status="deleted" if deleted else "succeeded",
                deleted_at=datetime.now(timezone.utc) if deleted else None,
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/{workspace}/{doc_id}/dv_{doc_id}/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status=status,
                attempt=1,
                started_at=datetime.now(timezone.utc),
                total_pages=1,
                result_key=result_key,
            )
        )


# ---------------------------------------------------------------------------
# Empty input
# ---------------------------------------------------------------------------


def test_empty_run_id_result_is_404_not_410(client):
    """Empty path segment never reaches the deleted-doc guard."""
    resp = client.get("/api/v1/runs//result", headers={"X-Workspace": "ws_depth"})
    # Starlette collapses/misses the empty segment → 404 (route miss), not 500.
    # The response format may differ from the production envelope (FastAPI default).
    assert resp.status_code in (404, 405), resp.text
    # Must never be 410 DOCUMENT_DELETED for an empty path.
    if resp.status_code == 410:
        pytest.fail("Empty run id must not trigger 410 DOCUMENT_DELETED")


def test_empty_document_id_delete_is_404_envelope(client):
    resp = client.delete("/api/v1/documents/", headers={"X-Workspace": "ws_depth"})
    # Empty path segment → route miss (404/405), never 410.
    assert resp.status_code in (404, 405), resp.text
    assert resp.status_code != 410


def test_whitespace_run_id_is_404_not_410(client):
    """A whitespace id is a miss, not a soft-deleted parent."""
    resp = client.get(
        "/api/v1/runs/%20%20/result",
        headers={"X-Workspace": "ws_depth"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "RUN_NOT_FOUND"


def test_unknown_empty_run_stays_404_on_every_content_route(client):
    """410 only for known runs of deleted docs — empty/unknown stay 404."""
    for path in (
        "/api/v1/runs/run_missing/result",
        "/api/v1/runs/run_missing/export?format=md",
        "/api/v1/runs/run_missing/artifacts",
        "/api/v1/runs/run_missing/pages/1",
        "/api/v1/runs/run_missing/pages/1/image",
    ):
        resp = client.get(path, headers={"X-Workspace": "ws_depth"})
        assert resp.status_code == 404, (path, resp.text)
        assert resp.json()["code"] == "RUN_NOT_FOUND", path


# ---------------------------------------------------------------------------
# Vietnamese unicode
# ---------------------------------------------------------------------------


def test_vietnamese_display_name_soft_delete_410(client):
    """Unicode filename survives upload; after delete the 410 body is pure envelope."""
    filename = "Hóa đơn tháng 12 — số 01.pdf"
    run_id, doc_id = _upload_process_delete(client, filename=filename)

    resp = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_depth"})
    body = _assert_gone_envelope(resp)
    # Envelope must not echo the unicode display name or content.
    assert "Hóa" not in resp.text
    assert "Hóa" not in str(body)
    assert "Hello OpenDoc" not in resp.text


def test_nfd_display_name_matches_nfc_after_delete(client):
    """NFD-uploaded doc is soft-deleted and its run 410s the same as NFC."""
    nfc = "Báo cáo tài chính.pdf"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfd != nfc  # precomposed vs decomposed diacritics

    resp = _upload(client, workspace="ws_nfd", filename=nfd)
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["processing_run_id"]
    doc_id = resp.json()["document_id"]
    _drain_worker()

    dele = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_nfd"})
    assert dele.status_code == 200, dele.text

    gone = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_nfd"})
    _assert_gone_envelope(gone)


def test_unicode_run_id_unknown_stays_404_envelope(client):
    """Vietnamese/emoji run ids miss with RUN_NOT_FOUND, never DOCUMENT_DELETED."""
    for rid in ("run_không_tồn_tại", "run_🙂", "run_"):
        resp = client.get(f"/api/v1/runs/{rid}/result", headers={"X-Workspace": "ws_depth"})
        assert resp.status_code == 404, (rid, resp.text)
        body = resp.json()
        assert set(body) == ERROR_ENVELOPE_KEYS
        assert body["code"] == "RUN_NOT_FOUND"
        assert body["code"] != "DOCUMENT_DELETED"


def test_unicode_document_delete_missing_is_404(client):
    resp = client.delete(
        "/api/v1/documents/doc_không_có",
        headers={"X-Workspace": "ws_depth"},
    )
    assert resp.status_code == 404, resp.text
    body = resp.json()
    assert set(body) == ERROR_ENVELOPE_KEYS
    assert body["code"] == "DOCUMENT_NOT_FOUND"


# ---------------------------------------------------------------------------
# Boundary values
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("page_number", [0, -1, 2**31 - 1, 999999])
def test_boundary_page_numbers_still_410_after_delete(client, page_number):
    """410 is raised before page lookup — any page number is GONE, not 404."""
    run_id, _ = _upload_process_delete(client)
    resp = client.get(
        f"/api/v1/runs/{run_id}/pages/{page_number}",
        headers={"X-Workspace": "ws_depth"},
    )
    _assert_gone_envelope(resp)

    img = client.get(
        f"/api/v1/runs/{run_id}/pages/{page_number}/image",
        headers={"X-Workspace": "ws_depth"},
    )
    _assert_gone_envelope(img)


@pytest.mark.parametrize("fmt", ["md", "markdown", "json", "txt"])
def test_all_export_formats_410_after_delete(client, fmt):
    run_id, _ = _upload_process_delete(client)
    resp = client.get(
        f"/api/v1/runs/{run_id}/export",
        params={"format": fmt},
        headers={"X-Workspace": "ws_depth"},
    )
    _assert_gone_envelope(resp)


def test_double_soft_delete_second_is_404(client):
    """Second DELETE after soft-delete: get_document filters deleted → 404."""
    resp = _upload(client)
    doc_id = resp.json()["document_id"]
    first = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_depth"})
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "deleted"

    second = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_depth"})
    assert second.status_code == 404, second.text
    body = second.json()
    assert set(body) == ERROR_ENVELOPE_KEYS
    assert body["code"] == "DOCUMENT_NOT_FOUND"
    assert body["code"] != "DOCUMENT_DELETED"


def test_soft_delete_status_and_deleted_at_boundary(client):
    """Delete response carries status=deleted and an ISO-8601 deleted_at."""
    resp = _upload(client)
    doc_id = resp.json()["document_id"]
    dele = client.delete(f"/api/v1/documents/{doc_id}", headers={"X-Workspace": "ws_depth"})
    assert dele.status_code == 200, dele.text
    body = dele.json()
    assert set(body) == {"document_id", "status", "deleted_at"}
    assert body["status"] == "deleted"
    assert body["document_id"] == doc_id
    # Parseable timestamp (timezone-aware or naive — must not raise).
    parsed = datetime.fromisoformat(body["deleted_at"].replace("Z", "+00:00"))
    assert parsed.tzinfo is not None or parsed.year >= 2020


def test_run_status_endpoint_still_200_after_delete(client):
    """GET /runs/{id} (metadata only) is intentionally NOT 410 — contract check."""
    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}", headers={"X-Workspace": "ws_depth"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["processing_run_id"] == run_id


def test_page_zero_boundary_before_delete_is_not_410(client):
    """Control: page 0 on a live doc is 404 PAGE_NOT_FOUND, not 410."""
    resp = _upload(client)
    run_id = resp.json()["processing_run_id"]
    _drain_worker()
    resp = client.get(f"/api/v1/runs/{run_id}/pages/0", headers={"X-Workspace": "ws_depth"})
    assert resp.status_code in (404, 409), resp.text
    if resp.status_code == 404:
        assert resp.json()["code"] == "PAGE_NOT_FOUND"
        assert resp.json()["code"] != "DOCUMENT_DELETED"


def test_is_run_document_deleted_defensive_boundaries():
    """Missing version / missing document → False (never raises, never 410)."""
    from types import SimpleNamespace

    from opendoc_ai.db.repository import is_run_document_deleted

    class _FakeSession:
        def get(self, *_args, **_kwargs):
            return None

    run = SimpleNamespace(document_version_id="dv_missing")
    assert is_run_document_deleted(_FakeSession(), run) is False

    # Version present but document missing → still False.
    class _VersionOnlySession:
        def get(self, model, key, *_args, **_kwargs):
            name = getattr(model, "__name__", str(model))
            if name == "DocumentVersion":
                return SimpleNamespace(document_id="doc_gone")
            return None

    assert is_run_document_deleted(_VersionOnlySession(), run) is False


# ---------------------------------------------------------------------------
# Feature-flag off (OPENDOC_LLM_PROVIDER unset — production default)
# ---------------------------------------------------------------------------


def test_feature_flag_off_410_still_enforced(client, monkeypatch):
    """With the LLM feature flag off, soft-delete 410s are unchanged."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    from opendoc_ai.config import get_settings

    assert get_settings().llm_provider in (None, "")

    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_depth"})
    _assert_gone_envelope(resp)
    assert "Hello OpenDoc" not in resp.text


def test_feature_flag_off_export_and_artifacts_410(client, monkeypatch):
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    run_id, _ = _upload_process_delete(client)
    for path, params in (
        (f"/api/v1/runs/{run_id}/export", {"format": "md"}),
        (f"/api/v1/runs/{run_id}/export", {"format": "json"}),
        (f"/api/v1/runs/{run_id}/export", {"format": "txt"}),
        (f"/api/v1/runs/{run_id}/artifacts", None),
    ):
        resp = client.get(path, params=params, headers={"X-Workspace": "ws_depth"})
        _assert_gone_envelope(resp)


# ---------------------------------------------------------------------------
# Error envelope shape (exact)
# ---------------------------------------------------------------------------


def test_410_envelope_echoes_x_request_id(client):
    run_id, _ = _upload_process_delete(client)
    rid = "req_softdelete_depth"
    resp = client.get(
        f"/api/v1/runs/{run_id}/result",
        headers={"X-Workspace": "ws_depth", "X-Request-Id": rid},
    )
    body = _assert_gone_envelope(resp, request_id=rid)
    assert body["details"] == {}


def test_410_envelope_generates_request_id_when_absent(client):
    run_id, _ = _upload_process_delete(client)
    resp = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_depth"})
    body = _assert_gone_envelope(resp)
    assert len(body["request_id"]) > 0


def test_410_envelope_exact_shape_all_routes(client):
    """Every soft-deleted content endpoint returns the identical envelope keys."""
    run_id, _ = _upload_process_delete(client)
    cases = [
        (f"/api/v1/runs/{run_id}/result", None),
        (f"/api/v1/runs/{run_id}/export", {"format": "md"}),
        (f"/api/v1/runs/{run_id}/artifacts", None),
        (f"/api/v1/runs/{run_id}/pages/1", None),
        (f"/api/v1/runs/{run_id}/pages/1/image", None),
    ]
    for path, params in cases:
        resp = client.get(path, params=params, headers={"X-Workspace": "ws_depth"})
        body = _assert_gone_envelope(resp)
        assert body["code"] == "DOCUMENT_DELETED"
        assert body["message"] == "document_deleted"
        # No content keys leak into the error body.
        assert "items" not in body
        assert "page" not in body
        assert "Hello OpenDoc" not in resp.text


def test_410_before_not_ready_guard(client):
    """Deleted parent wins over result_not_ready: a queued run of a deleted
    doc is 410, not 409 — the guard order is load-bearing."""
    _seed_soft_deleted_run(
        run_id="run_queued_gone",
        doc_id="doc_queued_gone",
        status="queued",
        result_key=None,
        deleted=True,
    )
    resp = client.get(
        "/api/v1/runs/run_queued_gone/result",
        headers={"X-Workspace": "ws_depth"},
    )
    _assert_gone_envelope(resp)

    # Control: same queued run *before* delete → 409 RESULT_NOT_READY.
    _seed_soft_deleted_run(
        run_id="run_queued_live",
        doc_id="doc_queued_live",
        status="queued",
        result_key=None,
        deleted=False,
    )
    live = client.get(
        "/api/v1/runs/run_queued_live/result",
        headers={"X-Workspace": "ws_depth"},
    )
    assert live.status_code == 409, live.text
    assert live.json()["code"] == "RESULT_NOT_READY"


def test_cross_workspace_run_of_deleted_doc_is_404(client):
    """Run ids are workspace-scoped: another workspace sees 404, not 410."""
    run_id, _ = _upload_process_delete(client, workspace="ws_owner")
    resp = client.get(f"/api/v1/runs/{run_id}/result", headers={"X-Workspace": "ws_other"})
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "RUN_NOT_FOUND"
    assert resp.json()["code"] != "DOCUMENT_DELETED"


def test_search_empty_query_and_deleted_doc_still_excludes(client, isolated_env):
    """RAG search with empty-ish queries: no crash; deleted doc never appears."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace
    from opendoc_ai.rag import Chunk, save_chunks, search

    init_db()
    with get_session() as session:
        ws = ensure_workspace(session, "default")
        session.add(
            Document(
                id="doc_vi_gone",
                workspace_id=ws.id,
                display_name="báo cáo.pdf",
                mime_type="application/pdf",
                file_size_bytes=10,
                sha256="1" * 64,
                status="deleted",
                deleted_at=datetime.now(timezone.utc),
            )
        )
        session.add(
            Document(
                id="doc_vi_alive",
                workspace_id=ws.id,
                display_name="hóa đơn.pdf",
                mime_type="application/pdf",
                file_size_bytes=10,
                sha256="2" * 64,
                status="succeeded",
            )
        )
        session.flush()
        save_chunks(
            session,
            ws.id,
            "doc_vi_gone",
            None,
            [Chunk(text="báo cáo tài chính ẩn", page=1, element_ids=["a"], chunk_index=0)],
        )
        save_chunks(
            session,
            ws.id,
            "doc_vi_alive",
            None,
            [Chunk(text="hóa đơn bán hàng công khai", page=1, element_ids=["b"], chunk_index=0)],
        )

        # Empty / whitespace query: rejected up-front (ValueError), no crash.
        with pytest.raises(ValueError):
            search(session, ws.id, "", top_k=5)
        with pytest.raises(ValueError):
            search(session, ws.id, "   ", top_k=5)

        # Distinctive deleted-doc term: zero hits.
        assert search(session, ws.id, "ẩn", top_k=10) == []
        # Alive term still surfaces.
        hits = search(session, ws.id, "công khai", top_k=10)
        assert hits and all(h.document_id == "doc_vi_alive" for h in hits)
