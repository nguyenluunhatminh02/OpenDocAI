"""Tests for per-workspace storage quota and rate limit (api/quota.py).

Covers: quota exceeded, sliding-window reset, and disabled-when-None.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from opendoc_ai.api.quota import (
    QuotaExceeded,
    check_rate,
    enforce_quota,
    reset_rate_state,
    workspace_usage_bytes,
)
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Artifact, Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace


@pytest.fixture(autouse=True)
def isolate_db(tmp_path, monkeypatch):
    """Isolate each test in its own data dir + sqlite db."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_RPM", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_state()

    init_db()

    yield

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_state()


def _add_doc(session, ws_id: str, size: int, *, deleted: bool = False) -> Document:
    doc = Document(
        workspace_id=ws_id,
        display_name=f"doc_{size}.pdf",
        mime_type="application/pdf",
        file_size_bytes=size,
        sha256=f"{size:064d}"[:64],
        status="deleted" if deleted else "uploaded",
        deleted_at=datetime.now(timezone.utc) if deleted else None,
    )
    session.add(doc)
    session.flush()
    return doc


def _add_artifact(session, ws_id: str, size: int) -> Artifact:
    doc = _add_doc(session, ws_id, 1)
    version = DocumentVersion(
        document_id=doc.id,
        version_number=1,
        source_object_key=f"objects/{ws_id}/source.bin",
        sha256="c" * 64,
    )
    session.add(version)
    session.flush()
    run = ProcessingRun(
        document_version_id=version.id,
        workspace_id=ws_id,
        pipeline_profile="balanced-v1",
        engine_name="test",
        engine_version="0.0.0",
        status="succeeded",
    )
    session.add(run)
    session.flush()
    art = Artifact(
        processing_run_id=run.id,
        artifact_type="markdown",
        object_key=f"objects/{ws_id}/out.md",
        mime_type="text/markdown",
        size_bytes=size,
    )
    session.add(art)
    session.flush()
    return art


# ---------------------------------------------------------------------------
# workspace_usage_bytes
# ---------------------------------------------------------------------------


def test_workspace_usage_empty():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-empty")
        assert workspace_usage_bytes(session, ws.id) == 0


def test_workspace_usage_sums_documents_and_artifacts():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-sum")
        _add_doc(session, ws.id, 1000)
        _add_doc(session, ws.id, 2000)
        _add_artifact(session, ws.id, 500)
        # 1000 + 2000 + (1 source + 500 artifact) = 3501
        assert workspace_usage_bytes(session, ws.id) == 3501


def test_workspace_usage_excludes_deleted_documents():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-deleted")
        _add_doc(session, ws.id, 1000)
        _add_doc(session, ws.id, 2000, deleted=True)
        assert workspace_usage_bytes(session, ws.id) == 1000


def test_workspace_usage_isolated_per_workspace():
    with get_session() as session:
        ws1 = ensure_workspace(session, "ws-a")
        ws2 = ensure_workspace(session, "ws-b")
        _add_doc(session, ws1.id, 400)
        _add_doc(session, ws2.id, 100)
        assert workspace_usage_bytes(session, ws1.id) == 400
        assert workspace_usage_bytes(session, ws2.id) == 100


# ---------------------------------------------------------------------------
# enforce_quota
# ---------------------------------------------------------------------------


def test_enforce_quota_allows_under(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-ok")
        _add_doc(session, ws.id, 500)
        enforce_quota(session, ws.id, 400)  # 900 <= 1000


def test_enforce_quota_allows_exact(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-exact")
        _add_doc(session, ws.id, 500)
        enforce_quota(session, ws.id, 500)  # 1000 == 1000


def test_enforce_quota_exceeded(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-over")
        _add_doc(session, ws.id, 800)
        with pytest.raises(QuotaExceeded) as exc:
            enforce_quota(session, ws.id, 300)  # 1100 > 1000
        assert exc.value.used_bytes == 800
        assert exc.value.quota_bytes == 1000
        assert exc.value.incoming_bytes == 300


def test_enforce_quota_disabled_when_none():
    """OPENDOC_QUOTA_BYTES_PER_WORKSPACE unset (None) → no enforcement."""
    with get_session() as session:
        ws = ensure_workspace(session, "ws-none")
        _add_doc(session, ws.id, 999999)
        enforce_quota(session, ws.id, 999999)  # must not raise


def test_enforce_quota_none_setting_allows_huge_incoming(monkeypatch):
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-none2")
        enforce_quota(session, ws.id, 10**12)


# ---------------------------------------------------------------------------
# check_rate
# ---------------------------------------------------------------------------


def test_check_rate_allows_under_limit(monkeypatch):
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "3")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    for _ in range(3):
        assert check_rate("ws-rate") is True
    assert check_rate("ws-rate") is False


def test_check_rate_window_resets(monkeypatch):
    """After the 60-second window the bucket is cleared and requests pass again."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "2")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    assert check_rate("ws-reset", now=1000.0) is True
    assert check_rate("ws-reset", now=1001.0) is True
    assert check_rate("ws-reset", now=1002.0) is False

    # Window is 60s; at t=1061 both original hits fall out of the window.
    assert check_rate("ws-reset", now=1061.0) is True
    assert check_rate("ws-reset", now=1062.0) is True
    assert check_rate("ws-reset", now=1063.0) is False


def test_check_rate_isolated_per_workspace(monkeypatch):
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "1")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    assert check_rate("ws-x") is True
    assert check_rate("ws-x") is False
    # Different workspace has its own bucket.
    assert check_rate("ws-y") is True


def test_check_rate_disabled_when_none():
    """OPENDOC_RATE_LIMIT_RPM unset (None) → always allowed."""
    for _ in range(100):
        assert check_rate("ws-unlimited") is True


def test_check_rate_denied_not_recorded(monkeypatch):
    """Denied hits are not recorded, so the window state is unchanged."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "1")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    assert check_rate("ws-deny", now=5000.0) is True
    assert check_rate("ws-deny", now=5001.0) is False
    assert check_rate("ws-deny", now=5002.0) is False
    # Original hit at t=5000 still counts; after window expiry it clears.
    assert check_rate("ws-deny", now=5061.0) is True


def test_reset_rate_state_clears_buckets(monkeypatch):
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "1")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    assert check_rate("ws-reset2") is True
    assert check_rate("ws-reset2") is False
    reset_rate_state()
    assert check_rate("ws-reset2") is True
