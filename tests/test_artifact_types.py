"""Artifact type CHECK constraint coverage (models.Artifact).

The pipeline emits dynamic artifact types (``extraction``, ``extraction_llm``,
``page_image_pNNNN``) that must be accepted by ``ck_artifacts_artifact_type``,
while unknown types must still be rejected.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import ARTIFACT_TYPES, Artifact, ProcessingRun


@pytest.fixture(autouse=True)
def isolate_db(tmp_path, monkeypatch):
    """Isolate each test in its own data dir + sqlite db (fresh schema)."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")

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


def _insert_artifact(session, run_id: str, artifact_type: str) -> Artifact:
    artifact = Artifact(
        processing_run_id=run_id,
        artifact_type=artifact_type,
        object_key=f"runs/{run_id}/{artifact_type}",
        mime_type="application/octet-stream",
        size_bytes=1,
    )
    session.add(artifact)
    return artifact


@pytest.mark.parametrize(
    "artifact_type",
    ["extraction", "extraction_llm", "page_image_p0001"],
)
def test_pipeline_artifact_types_accepted(artifact_type: str) -> None:
    """extraction / extraction_llm / page_image_pNNNN pass the CHECK."""
    assert artifact_type in ARTIFACT_TYPES or artifact_type.startswith(
        "page_image_p"
    )
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, artifact_type)
    with get_session() as session:
        rows = session.query(Artifact).all()
        assert len(rows) == 1
        assert rows[0].artifact_type == artifact_type


def test_bogus_artifact_type_rejected() -> None:
    """Unknown types still violate ck_artifacts_artifact_type."""
    with get_session() as session:
        run_id = _seed_run(session)
        _insert_artifact(session, run_id, "bogus_type")
        with pytest.raises(IntegrityError) as excinfo:
            session.flush()
        assert "ck_artifacts_artifact_type" in str(excinfo.value) or "CHECK" in str(
            excinfo.value
        ).upper()
        session.rollback()
