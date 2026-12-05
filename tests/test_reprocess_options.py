"""FR-008: per-run pipeline options on POST /documents/{id}/process.

Covers:
- ``parse_run_options`` accepts only the four whitelisted keys and validates
  their types/ranges; unknown or malformed values are dropped.
- The /process endpoint persists the overrides (plus the effective profile)
  into ``processing_runs.config_json``.
- The worker applies those overrides via ``settings.model_copy(update=...)``
  when running the claimed run — asserted by spying on the ``settings``
  argument received by ``run_pipeline``.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.api.run_options import parse_run_options
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import ProcessingRun
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# parse_run_options unit tests
# ---------------------------------------------------------------------------


class TestParseRunOptions:
    def test_empty_body_returns_empty_dict(self):
        assert parse_run_options(None) == {}
        assert parse_run_options({}) == {}

    def test_all_valid_keys_accepted(self):
        body = {
            "pipeline_profile": "fast-v1",
            "enable_ocr": False,
            "render_dpi": 300,
            "render_page_images": True,
        }
        assert parse_run_options(body) == body

    def test_partial_body_kept_as_is(self):
        assert parse_run_options({"enable_ocr": True}) == {"enable_ocr": True}

    def test_unknown_keys_dropped(self):
        options = parse_run_options({"evil": 1, "enable_ocr": True, "other": "x"})
        assert options == {"enable_ocr": True}

    def test_wrong_types_dropped(self):
        options = parse_run_options(
            {
                "pipeline_profile": 42,
                "enable_ocr": "yes",
                "render_dpi": "300",
                "render_page_images": 1,
            }
        )
        assert options == {}

    def test_render_dpi_range_enforced(self):
        assert parse_run_options({"render_dpi": 71}) == {}
        assert parse_run_options({"render_dpi": 601}) == {}
        assert parse_run_options({"render_dpi": 72}) == {"render_dpi": 72}
        assert parse_run_options({"render_dpi": 600}) == {"render_dpi": 600}

    def test_blank_profile_dropped(self):
        assert parse_run_options({"pipeline_profile": "   "}) == {}

    def test_bool_is_not_accepted_as_int(self):
        # bool is a subclass of int; must not sneak through as a DPI.
        assert parse_run_options({"render_dpi": True}) == {}


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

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


@pytest.fixture()
def worker_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()
    get_worker_metrics().reset()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()


def _upload(client, name: str = "simple.pdf") -> dict:
    data = (FIXTURES / name).read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": (name, data, "application/pdf")},
        headers={"X-Workspace": "default"},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()


def _run_config(run_id: str) -> dict:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        assert run is not None
        return json.loads(run.config_json or "{}")


def _ingest_with_config(store: LocalObjectStore, config_json: str) -> str:
    """Seed a queued run carrying ``config_json``; returns the run_id."""
    import hashlib

    from opendoc_ai.db.models import Document, DocumentVersion, Workspace

    data = (FIXTURES / "simple.pdf").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = "sources/simple.pdf"
    store.put(key, data, content_type="application/pdf")

    with get_session() as session:
        ws = session.query(Workspace).filter(Workspace.name == "default").one()
        doc = Document(
            workspace_id=ws.id,
            display_name="simple.pdf",
            mime_type="application/pdf",
            file_size_bytes=len(data),
            sha256=sha,
            status="uploaded",
        )
        session.add(doc)
        session.flush()
        version = DocumentVersion(
            document_id=doc.id,
            version_number=1,
            source_object_key=key,
            sha256=sha,
            page_count=1,
        )
        session.add(version)
        session.flush()
        run = ProcessingRun(
            document_version_id=version.id,
            workspace_id=ws.id,
            pipeline_profile="balanced-v1",
            engine_name="pipeline",
            engine_version="0.1.0",
            config_json=config_json,
            status="queued",
        )
        session.add(run)
        session.flush()
        return run.id


class _FakePipelineResult:
    """Minimal stand-in for PipelineResult accepted by worker success path."""

    def __init__(self) -> None:
        from datetime import datetime, timezone

        from opendoc_ai.quality import QualityReport
        from opendoc_ai.schemas import CanonicalDocument, DocumentMeta, Page, Processing

        self.document = CanonicalDocument(
            schema_version="1.0",
            document=DocumentMeta(
                id="doc_x",
                source_name="x.pdf",
                mime_type="application/pdf",
                sha256="0" * 64,
                page_count=1,
                languages=[],
            ),
            processing=Processing(
                processing_run_id="run_x",
                engine="pipeline",
                engine_version="0.1.0",
                pipeline_profile="balanced-v1",
                started_at=datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
            ),
            pages=[
                Page(
                    page_number=1,
                    width=100.0,
                    height=100.0,
                    bbox_reference="crop_box",
                    applied_rotation_deg=0,
                    deskew_angle_deg=0.0,
                    render_dpi=None,
                    rendered_image_key=None,
                    elements=[],
                )
            ],
            warnings=[],
            artifacts=[],
        )
        self.quality = QualityReport(status="succeeded", metrics={"pages": 1})
        self.artifacts = {"canonical_document": b"{}", "markdown": b"", "manifest": b"{}"}


# ---------------------------------------------------------------------------
# API: config_json persistence
# ---------------------------------------------------------------------------


class TestProcessEndpointPersistsOptions:
    def test_no_body_stores_default_profile(self, client):
        body = _upload(client)
        resp = client.post(f"/api/v1/documents/{body['document_id']}/process")
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["processing_run_id"]
        cfg = _run_config(run_id)
        assert cfg["pipeline_profile"] == "balanced-v1"
        assert "enable_ocr" not in cfg

    def test_full_body_stores_overrides(self, client):
        body = _upload(client)
        payload = {
            "pipeline_profile": "fast-v1",
            "enable_ocr": False,
            "render_dpi": 300,
            "render_page_images": True,
        }
        resp = client.post(
            f"/api/v1/documents/{body['document_id']}/process",
            json=payload,
        )
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["processing_run_id"]

        cfg = _run_config(run_id)
        assert cfg["pipeline_profile"] == "fast-v1"
        assert cfg["enable_ocr"] is False
        assert cfg["render_dpi"] == 300
        assert cfg["render_page_images"] is True

        # pipeline_profile column mirrors the effective profile.
        with get_session() as session:
            run = session.get(ProcessingRun, run_id)
            assert run.pipeline_profile == "fast-v1"

    def test_partial_body_stores_only_provided_keys(self, client):
        body = _upload(client)
        resp = client.post(
            f"/api/v1/documents/{body['document_id']}/process",
            json={"enable_ocr": True},
        )
        assert resp.status_code == 202, resp.text
        cfg = _run_config(resp.json()["processing_run_id"])
        assert cfg == {"enable_ocr": True, "pipeline_profile": "balanced-v1"}

    def test_invalid_values_ignored(self, client):
        body = _upload(client)
        resp = client.post(
            f"/api/v1/documents/{body['document_id']}/process",
            json={"enable_ocr": "nope", "render_dpi": 99999, "unknown": 1},
        )
        assert resp.status_code == 202, resp.text
        cfg = _run_config(resp.json()["processing_run_id"])
        assert cfg == {"pipeline_profile": "balanced-v1"}

    def test_query_profile_still_works(self, client):
        body = _upload(client)
        resp = client.post(
            f"/api/v1/documents/{body['document_id']}/process",
            params={"pipeline_profile": "query-v1"},
        )
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["processing_run_id"]
        cfg = _run_config(run_id)
        assert cfg["pipeline_profile"] == "query-v1"


# ---------------------------------------------------------------------------
# Worker: overrides applied to settings passed to run_pipeline
# ---------------------------------------------------------------------------


class TestWorkerAppliesRunOverrides:
    def test_settings_spy_receives_overrides(self, worker_env, monkeypatch):
        store = worker_env
        config_json = json.dumps(
            {
                "pipeline_profile": "fast-v1",
                "enable_ocr": False,
                "render_dpi": 300,
                "render_page_images": True,
            }
        )
        _ingest_with_config(store, config_json)

        captured: dict = {}

        def spy_pipeline(*args, **kwargs):
            captured["settings"] = kwargs.get("settings")
            captured["pipeline_profile"] = kwargs.get("pipeline_profile")
            return _FakePipelineResult()

        monkeypatch.setattr(worker_module, "run_pipeline", spy_pipeline)
        assert worker_module.process_one(store) is True

        settings = captured["settings"]
        assert settings is not None
        assert settings.enable_ocr is False
        assert settings.render_dpi == 300
        assert settings.render_page_images is True
        # Profile is forwarded separately, not as a Settings field.
        assert captured["pipeline_profile"] == "fast-v1"

        # The global settings object must not be mutated: env default
        # enable_ocr=false / render_dpi=200 / render_page_images=false.
        global_settings = config.get_settings()
        assert global_settings is not settings
        assert global_settings.render_dpi == 200
        assert global_settings.render_page_images is False

    def test_no_config_leaves_settings_untouched(self, worker_env, monkeypatch):
        store = worker_env
        _ingest_with_config(store, "{}")

        captured: dict = {}

        def spy_pipeline(*args, **kwargs):
            captured["settings"] = kwargs.get("settings")
            return _FakePipelineResult()

        monkeypatch.setattr(worker_module, "run_pipeline", spy_pipeline)
        assert worker_module.process_one(store) is True

        assert captured["settings"] is config.get_settings()

    def test_malformed_config_json_is_ignored(self, worker_env, monkeypatch):
        store = worker_env
        _ingest_with_config(store, "{not valid json")

        captured: dict = {}

        def spy_pipeline(*args, **kwargs):
            captured["settings"] = kwargs.get("settings")
            return _FakePipelineResult()

        monkeypatch.setattr(worker_module, "run_pipeline", spy_pipeline)
        assert worker_module.process_one(store) is True
        assert captured["settings"] is config.get_settings()

    def test_out_of_range_dpi_not_applied(self, worker_env, monkeypatch):
        store = worker_env
        _ingest_with_config(store, json.dumps({"render_dpi": 5000}))

        captured: dict = {}

        def spy_pipeline(*args, **kwargs):
            captured["settings"] = kwargs.get("settings")
            return _FakePipelineResult()

        monkeypatch.setattr(worker_module, "run_pipeline", spy_pipeline)
        assert worker_module.process_one(store) is True
        assert captured["settings"].render_dpi == config.get_settings().render_dpi

    def test_parse_then_apply_roundtrip(self, worker_env, monkeypatch):
        """parse_run_options output applied via _apply_run_overrides matches."""
        options = parse_run_options(
            {"enable_ocr": False, "render_dpi": 150, "render_page_images": True}
        )
        config_json = json.dumps({**options, "pipeline_profile": "balanced-v1"})
        store = worker_env
        _ingest_with_config(store, config_json)

        captured: dict = {}

        def spy_pipeline(*args, **kwargs):
            captured["settings"] = kwargs.get("settings")
            return _FakePipelineResult()

        monkeypatch.setattr(worker_module, "run_pipeline", spy_pipeline)
        assert worker_module.process_one(store) is True
        s = captured["settings"]
        assert s.enable_ocr is False
        assert s.render_dpi == 150
        assert s.render_page_images is True
