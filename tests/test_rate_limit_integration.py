"""Integration-style tests for rate limiting + storage quota helpers.

Covers, on a throwaway FastAPI app (``api/app.py`` is never touched):

* ``opendoc_ai.api.ratelimit`` — after N requests inside the sliding window
  the next one returns HTTP 429 with the control-plane envelope
  ``code == "RATE_LIMITED"`` (dependency and middleware shapes), plus the
  507 ``STORAGE_QUOTA_EXCEEDED`` envelope from ``check_storage_quota``.
* ``opendoc_ai.api.quota`` — ``enforce_quota`` raises ``QuotaExceeded`` when
  ``used + incoming`` exceeds ``OPENDOC_QUOTA_BYTES_PER_WORKSPACE``.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from opendoc_ai.api.quota import (
    QuotaExceeded,
    check_rate,
    enforce_quota,
    reset_rate_state,
    workspace_usage_bytes,
)
from opendoc_ai.api.ratelimit import (
    RATE_LIMITED_CODE,
    STORAGE_QUOTA_EXCEEDED_CODE,
    CodeHTTPException,
    RateLimitExceeded,
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
    StorageQuotaExceeded,
    StorageQuotaMiddleware,
    check_storage_quota,
    envelope_exception_handler,
    install_rate_limiting,
    rate_limit_dependency,
    require_rate_limit,
    require_storage_quota,
    reset_rate_limiters,
    workspace_storage_used_bytes,
)
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Artifact, Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import ensure_workspace


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """Per-test settings + fresh DB and limiter state."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "0")
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "0")
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_RPM", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_limiters()
    reset_rate_state()

    init_db()

    yield

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_limiters()
    reset_rate_state()


def _reload_settings() -> None:
    import opendoc_ai.config as config

    config.get_settings.cache_clear()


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
# ratelimit.py: sliding-window unit behaviour
# ---------------------------------------------------------------------------


def test_limiter_returns_429_envelope_after_n_requests_within_window():
    """N allowed hits inside the window, then the N+1st is denied with retry_after."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=3, window_seconds=60.0, clock=lambda: 100.0)

    for i in range(3):
        decision = limiter.hit("ws|key")
        assert decision.allowed is True
        assert decision.remaining == 3 - (i + 1)

    denied = limiter.hit("ws|key")
    assert denied.allowed is False
    assert denied.remaining == 0
    assert denied.limit_per_minute == 3
    assert 0.0 < denied.retry_after_seconds <= 60.0


def test_limiter_denied_request_raises_rate_limited_envelope():
    """_enforce path: N+1st hit raises RateLimitExceeded (429 / RATE_LIMITED)."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=2, window_seconds=60.0, clock=lambda: 0.0)

    from opendoc_ai.api.ratelimit import _enforce_rate_limit
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/test",
        "headers": [(b"x-workspace", b"ws1"), (b"x-api-key", b"key1")],
        "query_string": b"",
    }

    for _ in range(2):
        decision = _enforce_rate_limit(Request(scope, None), limiter)
        assert decision.allowed is True

    with pytest.raises(RateLimitExceeded) as exc:
        _enforce_rate_limit(Request(scope, None), limiter)

    assert exc.value.status_code == 429
    assert exc.value.code == RATE_LIMITED_CODE
    assert exc.value.headers["Retry-After"] == "60"
    assert exc.value.details["limit_per_minute"] == 2
    assert exc.value.details["window_seconds"] == 60.0
    assert exc.value.details["retry_after_seconds"] == 60


def test_rate_limit_envelope_exception_handler_shape():
    """CodeHTTPException renders as the standard control-plane envelope."""
    import asyncio
    import json

    from starlette.requests import Request

    exc = RateLimitExceeded(retry_after_seconds=12.2, limit_per_minute=5)
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": [], "query_string": b""}
    response = asyncio.run(envelope_exception_handler(Request(scope, None), exc))

    assert response.status_code == 429

    body = json.loads(response.body)
    assert body["code"] == RATE_LIMITED_CODE
    assert body["message"] == "rate limit exceeded"
    assert body["request_id"].startswith("req_")
    assert body["details"]["limit_per_minute"] == 5
    assert response.headers["Retry-After"] == "13"


def test_limiter_unlimited_when_zero():
    limiter = SlidingWindowRateLimiter(limit_per_minute=0)
    for _ in range(50):
        assert limiter.hit("any").allowed is True


def test_limiter_window_expiry_allows_again():
    ticks = iter([0.0, 1.0, 2.0, 61.0])
    limiter = SlidingWindowRateLimiter(limit_per_minute=2, window_seconds=60.0, clock=lambda: next(ticks))

    assert limiter.hit("k").allowed is True
    assert limiter.hit("k").allowed is True
    assert limiter.hit("k").allowed is False
    # Both earlier hits are older than 60s at t=61 → allowed again.
    assert limiter.hit("k").allowed is True


def test_limiter_buckets_are_per_key():
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0, clock=lambda: 0.0)
    assert limiter.hit("a").allowed is True
    assert limiter.hit("a").allowed is False
    assert limiter.hit("b").allowed is True


# ---------------------------------------------------------------------------
# ratelimit.py: throwaway FastAPI app — dependency shape
# ---------------------------------------------------------------------------


def _rate_limited_app(limiter: SlidingWindowRateLimiter) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.get("/ping")
    def ping(decision=Depends(rate_limit_dependency(limiter))):
        return {"allowed": True, "remaining": decision.remaining}

    return app


def test_dependency_returns_429_rate_limited_after_n_requests():
    limiter = SlidingWindowRateLimiter(limit_per_minute=3, window_seconds=60.0, clock=lambda: 0.0)
    client = TestClient(_rate_limited_app(limiter))
    headers = {"X-Workspace": "ws1", "X-API-Key": "key1", "x-request-id": "req_abc123"}

    for i in range(3):
        response = client.get("/ping", headers=headers)
        assert response.status_code == 200
        assert response.json()["remaining"] == 3 - (i + 1)

    response = client.get("/ping", headers=headers)
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == RATE_LIMITED_CODE
    assert body["request_id"] == "req_abc123"
    assert body["details"]["limit_per_minute"] == 3
    assert body["details"]["window_seconds"] == 60.0
    assert response.headers["Retry-After"] == "60"


def test_dependency_uses_settings_driven_limiter(monkeypatch):
    """require_rate_limit honours OPENDOC_RATE_LIMIT_PER_MINUTE."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "2")
    _reload_settings()
    reset_rate_limiters()

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.get("/ping")
    def ping(decision=Depends(require_rate_limit)):
        return {"allowed": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws9", "X-API-Key": "key9"}

    assert client.get("/ping", headers=headers).status_code == 200
    assert client.get("/ping", headers=headers).status_code == 200
    response = client.get("/ping", headers=headers)
    assert response.status_code == 429
    assert response.json()["code"] == RATE_LIMITED_CODE

    # A different workspace/API-key bucket is unaffected.
    other = {"X-Workspace": "ws10", "X-API-Key": "key9"}
    assert client.get("/ping", headers=other).status_code == 200


# ---------------------------------------------------------------------------
# ratelimit.py: throwaway FastAPI app — middleware shape
# ---------------------------------------------------------------------------


def test_middleware_returns_429_rate_limited_after_n_requests():
    limiter = SlidingWindowRateLimiter(limit_per_minute=2, window_seconds=60.0, clock=lambda: 5.0)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "key1"}

    first = client.get("/ping", headers=headers)
    assert first.status_code == 200
    assert first.headers["X-RateLimit-Limit"] == "2"
    assert first.headers["X-RateLimit-Remaining"] == "1"

    second = client.get("/ping", headers=headers)
    assert second.status_code == 200
    assert second.headers["X-RateLimit-Remaining"] == "0"

    third = client.get("/ping", headers=headers)
    assert third.status_code == 429
    body = third.json()
    assert body["code"] == RATE_LIMITED_CODE
    assert "request_id" in body
    assert third.headers["Retry-After"] == "60"
    assert third.headers["X-RateLimit-Remaining"] == "0"


def test_install_rate_limiting_blocks_and_passes_through(monkeypatch):
    """install_rate_limiting wires both middlewares + envelope handler."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "0")
    _reload_settings()
    reset_rate_limiters()

    app = FastAPI()
    install_rate_limiting(app)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "key1"}

    assert client.get("/ping", headers=headers).status_code == 200
    blocked = client.get("/ping", headers=headers)
    assert blocked.status_code == 429
    assert blocked.json()["code"] == RATE_LIMITED_CODE
    assert "Retry-After" in blocked.headers


# ---------------------------------------------------------------------------
# ratelimit.py: storage quota helpers
# ---------------------------------------------------------------------------


def test_check_storage_quota_raises_when_exceeded():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-quota")
        _add_doc(session, ws.id, 500)

        with pytest.raises(StorageQuotaExceeded) as exc:
            check_storage_quota(session, "ws-quota", 600, quota_bytes=1000)

        assert exc.value.status_code == 507
        assert exc.value.code == STORAGE_QUOTA_EXCEEDED_CODE
        assert exc.value.details == {
            "used_bytes": 500,
            "quota_bytes": 1000,
            "incoming_bytes": 600,
        }


def test_check_storage_quota_allows_up_to_exact_limit():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-exact")
        _add_doc(session, ws.id, 500)
        check_storage_quota(session, "ws-exact", 500, quota_bytes=1000)  # exactly at quota


def test_check_storage_quota_unlimited_when_zero():
    with get_session() as session:
        ensure_workspace(session, "ws-unlimited")
        check_storage_quota(session, "ws-unlimited", 10**12, quota_bytes=0)


def test_workspace_storage_used_bytes_excludes_deleted_and_unknown():
    with get_session() as session:
        ws = ensure_workspace(session, "ws-used")
        _add_doc(session, ws.id, 1000)
        _add_doc(session, ws.id, 2000, deleted=True)
        assert workspace_storage_used_bytes(session, "ws-used") == 1000
        assert workspace_storage_used_bytes(session, "does-not-exist") == 0


def test_storage_quota_dependency_returns_507_envelope(monkeypatch):
    """require_storage_quota blocks Content-Length over quota via the envelope."""
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "1000")
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws1")
        _add_doc(session, ws.id, 800)

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.post("/upload")
    def upload(incoming=Depends(require_storage_quota)):
        return {"allowed": True, "incoming": incoming}

    client = TestClient(app)

    blocked = client.post("/upload", content=b"x" * 300, headers={"X-Workspace": "ws1"})
    assert blocked.status_code == 507
    body = blocked.json()
    assert body["code"] == STORAGE_QUOTA_EXCEEDED_CODE
    assert body["details"] == {
        "used_bytes": 800,
        "quota_bytes": 1000,
        "incoming_bytes": 300,
    }

    ok = client.post("/upload", content=b"x" * 100, headers={"X-Workspace": "ws1"})
    assert ok.status_code == 200
    assert ok.json()["incoming"] == 100


def test_storage_quota_middleware_returns_507_envelope(monkeypatch):
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "500")
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws1")
        _add_doc(session, ws.id, 400)

    app = FastAPI()
    app.add_middleware(StorageQuotaMiddleware)

    @app.post("/upload")
    def upload():
        return {"ok": True}

    client = TestClient(app)
    response = client.post(
        "/upload",
        content=b"x" * 200,
        headers={"X-Workspace": "ws1", "Content-Length": "200"},
    )
    assert response.status_code == 507
    body = response.json()
    assert body["code"] == STORAGE_QUOTA_EXCEEDED_CODE
    assert body["details"]["used_bytes"] == 400
    assert body["details"]["incoming_bytes"] == 200


# ---------------------------------------------------------------------------
# quota.py: enforce_quota / check_rate helpers
# ---------------------------------------------------------------------------


def test_enforce_quota_raises_when_exceeded(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-q")
        _add_doc(session, ws.id, 800)

        with pytest.raises(QuotaExceeded) as exc:
            enforce_quota(session, ws.id, 300)  # 1100 > 1000

        assert exc.value.used_bytes == 800
        assert exc.value.quota_bytes == 1000
        assert exc.value.incoming_bytes == 300
        # Message carries the numbers for logs / envelope translation.
        assert "used=800" in str(exc.value)
        assert "quota=1000" in str(exc.value)
        assert "incoming=300" in str(exc.value)


def test_enforce_quota_allows_when_under(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-q-ok")
        _add_doc(session, ws.id, 500)
        _add_artifact(session, ws.id, 100)  # usage = 500 + (1 + 100) = 601
        assert workspace_usage_bytes(session, ws.id) == 601
        enforce_quota(session, ws.id, 399)  # 1000 == 1000, allowed
        enforce_quota(session, ws.id, 0)  # still under after re-check


def test_enforce_quota_counts_artifacts_then_raises(monkeypatch):
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1000")
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-q-art")
        _add_doc(session, ws.id, 500)
        _add_artifact(session, ws.id, 400)  # doc 1 + 500 + artifact 400 = 901
        assert workspace_usage_bytes(session, ws.id) == 901

        with pytest.raises(QuotaExceeded) as exc:
            enforce_quota(session, ws.id, 100)  # 1001 > 1000
        assert exc.value.used_bytes == 901

        enforce_quota(session, ws.id, 99)  # 1000 == 1000, allowed


def test_enforce_quota_unlimited_when_setting_none(monkeypatch):
    monkeypatch.delenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", raising=False)
    _reload_settings()

    with get_session() as session:
        ws = ensure_workspace(session, "ws-q-none")
        _add_doc(session, ws.id, 10**6)
        enforce_quota(session, ws.id, 10**12)  # must not raise


def test_check_rate_returns_false_after_n_within_window(monkeypatch):
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "3")
    _reload_settings()
    reset_rate_state()

    for _ in range(3):
        assert check_rate("ws-rate", now=1000.0) is True
    assert check_rate("ws-rate", now=1001.0) is False
    # Another workspace is unaffected.
    assert check_rate("ws-other", now=1001.0) is True


def test_check_rate_window_slides(monkeypatch):
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "1")
    _reload_settings()
    reset_rate_state()

    assert check_rate("ws-slide", now=0.0) is True
    assert check_rate("ws-slide", now=30.0) is False  # t=0 hit still inside 60s window
    # At t=61 the t=0 hit has expired (cutoff=1), so the call is allowed and
    # records a new hit at t=61; at t=62 that hit is still inside the window.
    assert check_rate("ws-slide", now=61.0) is True
    assert check_rate("ws-slide", now=62.0) is False


def test_check_rate_disabled_when_setting_none(monkeypatch):
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_RPM", raising=False)
    _reload_settings()
    reset_rate_state()

    for _ in range(100):
        assert check_rate("ws-unlimited") is True
