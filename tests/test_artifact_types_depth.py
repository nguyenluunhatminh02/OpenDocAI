"""Depth tests for artifact types (CHECK constraint + API surface).

Complements ``test_artifact_types.py`` with edge cases:

- empty / whitespace artifact_type strings
- Vietnamese unicode in object_key / mime_type (UTF-8 round-trip)
- boundary page numbers (p0000, p0001, p9999, p10000)
- feature-flag off: ``render_page_images=False`` produces no page_image_pNNNN
- error envelope shape on artifact-related 404/409 paths
"""

from __future__ import annotations

import importlib
import unicodedata
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import ARTIFACT_TYPES, Artifact, ProcessingRun

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# DB isolation fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolate_db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.delenv("OPENDOC_RENDER_PAGE_IMAGES", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    init_db()
    yield

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _seed_run(session) -> str:
    run = ProcessingRun(
        document_version_id="dv_missing",
        workspace_id="ws_x",
        pipeline_profile="balanced-v1",
        engine_name="pipeline",
        engine_version="0.1.0",
        status="queued",
    )
    session.add(run)
    session.flush()
    return run.id


def _insert_artifact(session, run_id: str, artifact_type: str, **kw) -> Artifact:
    artifact = Artifact(
        processing_run_id=run_id,
        artifact_type=artifact_type,
        object_key=kw.get("object_key", f"runs/{run_id}/{artifact_type}"),
        mime_type=kw.get("mime_type", "application/octet-stream"),
        size_bytes=kw.get("size_bytes", 1),
    )
    session.add(artifact)
    return artifact


# ---------------------------------------------------------------------------
# Empty / whitespace artifact_type
# ---------------------------------------------------------------------------


def test_empty_artifact_type_rejected() -> None:
    """Empty string violates the CHECK constraint."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, "")
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_whitespace_artifact_type_rejected() -> None:
    """Whitespace-only string violates the CHECK constraint."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, "   ")
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


# ---------------------------------------------------------------------------
# Vietnamese unicode in object_key / mime_type
# ---------------------------------------------------------------------------


def test_vietnamese_unicode_object_key_roundtrip() -> None:
    """UTF-8 Vietnamese characters in object_key survive a round-trip."""
    vn_key = "runs/run_x/tài_liệu_tiếng_việt_page_image_p0001"
    # Normalize to NFC to ensure consistent storage
    vn_key_nfc = unicodedata.normalize("NFC", vn_key)
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(
            session,
            run_id,
            "page_image_p0001",
            object_key=vn_key_nfc,
            mime_type="image/png",
        )
        session.flush()
    with get_session() as session:
        row = session.query(Artifact).filter_by(artifact_type="page_image_p0001").one()
        assert row.object_key == vn_key_nfc
        assert "tiếng_việt" in row.object_key


def test_vietnamese_mime_type_accepted() -> None:
    """Non-ASCII in mime_type column is stored verbatim (no validation at DB level)."""
    vn_mime = "application/tài-liệu"
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(
            session,
            run_id,
            "extraction",
            mime_type=vn_mime,
        )
        session.flush()
    with get_session() as session:
        row = session.query(Artifact).filter_by(artifact_type="extraction").one()
        assert row.mime_type == vn_mime


# ---------------------------------------------------------------------------
# Boundary page numbers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "page_num,expected_type",
    [
        (0, "page_image_p0000"),
        (1, "page_image_p0001"),
        (9999, "page_image_p9999"),
        (10000, "page_image_p10000"),
        (99999, "page_image_p99999"),
    ],
)
def test_boundary_page_numbers_accepted(page_num: int, expected_type: str) -> None:
    """Boundary page numbers produce valid page_image_pNNNN types."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, expected_type)
        session.flush()
    with get_session() as session:
        rows = session.query(Artifact).filter_by(artifact_type=expected_type).all()
        assert len(rows) == 1
        assert rows[0].artifact_type == expected_type


def test_page_image_pattern_matches_like_clause() -> None:
    """The CHECK constraint LIKE 'page_image_p%' accepts any suffix after the prefix."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, "page_image_pABC")
        session.flush()
    with get_session() as session:
        row = session.query(Artifact).filter_by(artifact_type="page_image_pABC").one()
        assert row.artifact_type == "page_image_pABC"


# ---------------------------------------------------------------------------
# Feature-flag off: render_page_images=False
# ---------------------------------------------------------------------------


def test_feature_flag_off_no_page_image_artifact(tmp_path) -> None:
    """When render_page_images=False, the pipeline emits no page_image_pNNNN."""
    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(enable_ocr=False, data_dir=tmp_path, render_page_images=False)
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_no_img",
        processing_run_id="run_no_img",
        settings=settings,
    )
    page_image_keys = [k for k in result.artifacts if k.startswith("page_image_p")]
    assert page_image_keys == []


def test_feature_flag_on_produces_page_image(tmp_path) -> None:
    """When render_page_images=True, the pipeline emits page_image_p0001."""
    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = Settings(enable_ocr=False, data_dir=tmp_path, render_page_images=True)
    result = run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_with_img",
        processing_run_id="run_with_img",
        settings=settings,
    )
    assert "page_image_p0001" in result.artifacts


# ---------------------------------------------------------------------------
# Error envelope shape on artifact-related API paths
# ---------------------------------------------------------------------------


def _build_client(monkeypatch) -> "TestClient":
    from fastapi.testclient import TestClient

    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    return TestClient(api_app.app)


def _assert_error_envelope(resp, *, status: int, code: str | None = None) -> dict:
    assert resp.status_code == status
    body = resp.json()
    assert set(body) >= {"code", "message", "request_id", "details"}
    if code is not None:
        assert body["code"] == code
    return body


def test_page_image_not_found_envelope(tmp_path, monkeypatch) -> None:
    """404 on missing page image returns the standard error envelope."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    init_db()

    import opendoc_ai.api.app as api_app
    importlib.reload(api_app)
    client = TestClient(api_app.app)

    # Seed a workspace + run with no page image artifact
    from opendoc_ai.db.models import Document, DocumentVersion, Workspace

    with get_session() as session:
        ws = Workspace(name="ws_envelope_test")
        session.add(ws)
        session.flush()
        doc = Document(
            workspace_id=ws.id,
            display_name="test.pdf",
            mime_type="application/pdf",
            file_size_bytes=100,
            sha256="a" * 64,
            status="processed",
        )
        session.add(doc)
        session.flush()
        dv = DocumentVersion(
            document_id=doc.id,
            version_number=1,
            source_object_key="uploads/test.pdf",
            sha256="a" * 64,
        )
        session.add(dv)
        session.flush()
        run = ProcessingRun(
            document_version_id=dv.id,
            workspace_id=ws.id,
            pipeline_profile="balanced-v1",
            engine_name="pipeline",
            engine_version="0.1.0",
            status="succeeded",
        )
        session.add(run)
        session.flush()
        run_id = run.id

    resp = client.get(
        f"/api/v1/runs/{run_id}/pages/1/image",
        headers={"X-Workspace": "ws_envelope_test"},
    )
    body = _assert_error_envelope(resp, status=404, code="PAGE_IMAGE_NOT_FOUND")
    assert body["message"] == "page_image_not_found"
    assert body["request_id"].startswith("req_")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def test_run_not_found_envelope(tmp_path, monkeypatch) -> None:
    """404 on missing run returns the standard error envelope."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    init_db()

    import opendoc_ai.api.app as api_app
    importlib.reload(api_app)
    client = TestClient(api_app.app)

    # Seed workspace only
    from opendoc_ai.db.models import Workspace

    with get_session() as session:
        ws = Workspace(name="ws_run_not_found")
        session.add(ws)
        session.flush()

    resp = client.get(
        "/api/v1/runs/run_nonexistent/pages/1/image",
        headers={"X-Workspace": "ws_run_not_found"},
    )
    body = _assert_error_envelope(resp, status=404, code="RUN_NOT_FOUND")
    assert body["message"] == "run_not_found"

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


# ---------------------------------------------------------------------------
# All fixed ARTIFACT_TYPES accepted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("artifact_type", ARTIFACT_TYPES)
def test_all_fixed_artifact_types_accepted(artifact_type: str) -> None:
    """Every member of ARTIFACT_TYPES passes the CHECK constraint."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, artifact_type)
        session.flush()
    with get_session() as session:
        rows = session.query(Artifact).filter_by(artifact_type=artifact_type).all()
        assert len(rows) == 1
