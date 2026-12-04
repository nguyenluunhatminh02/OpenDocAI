"""Tests for sliding-window rate limiting and storage quota (Master Plan §17.2)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from opendoc_ai.api.ratelimit import (
    CodeHTTPException,
    RateLimitExceeded,
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
    StorageQuotaExceeded,
    StorageQuotaMiddleware,
    bucket_key,
    check_storage_quota,
    envelope_exception_handler,
    install_rate_limiting,
    require_rate_limit,
    require_storage_quota,
    reset_rate_limiters,
    workspace_storage_used_bytes,
)
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, Workspace
from opendoc_ai.db.repository import ensure_workspace

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolate_db(tmp_path, monkeypatch):
    """Isolate each test in its own data dir + sqlite db."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "0")
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "0")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_limiters()

    init_db()

    yield

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    reset_rate_limiters()


@pytest.fixture
def limiter():
    """Fresh rate limiter instance for unit tests."""
    return SlidingWindowRateLimiter(limit_per_minute=5, window_seconds=60.0)


# ---------------------------------------------------------------------------
# Unit tests: SlidingWindowRateLimiter
# ---------------------------------------------------------------------------


def test_limiter_allows_under_limit(limiter):
    """Requests under the limit are allowed."""
    for i in range(5):
        decision = limiter.hit("test-key")
        assert decision.allowed, f"Request {i+1} should be allowed"
        assert decision.remaining == 5 - (i + 1)


def test_limiter_blocks_over_limit(limiter):
    """Requests over the limit are blocked."""
    for _ in range(5):
        limiter.hit("test-key")
    decision = limiter.hit("test-key")
    assert not decision.allowed
    assert decision.retry_after_seconds > 0


def test_limiter_independent_keys(limiter):
    """Different keys have independent buckets."""
    for _ in range(5):
        limiter.hit("key-a")
    decision_a = limiter.hit("key-a")
    assert not decision_a.allowed

    decision_b = limiter.hit("key-b")
    assert decision_b.allowed


def test_limiter_unlimited():
    """limit_per_minute <= 0 disables limiting."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=0)
    for _ in range(100):
        decision = limiter.hit("test-key")
        assert decision.allowed


def test_limiter_sliding_window():
    """Old timestamps are dropped after the window expires."""
    timestamps = [0.0, 10.0, 20.0, 30.0, 40.0]
    idx = 0

    def clock():
        return timestamps[idx] if idx < len(timestamps) else timestamps[-1]

    limiter = SlidingWindowRateLimiter(limit_per_minute=3, window_seconds=60.0, clock=clock)

    for _ in range(3):
        decision = limiter.hit("test-key")
        assert decision.allowed
        idx += 1

    decision = limiter.hit("test-key")
    assert not decision.allowed
    idx += 1

    timestamps.append(70.0)
    idx += 1
    decision = limiter.hit("test-key")
    assert decision.allowed


def test_bucket_key_workspace_and_api_key():
    """Bucket key includes workspace and API key."""
    from starlette.testclient import TestClient

    app = FastAPI()

    @app.get("/test")
    def test_endpoint(request: Request):
        return {"key": bucket_key(request)}

    client = TestClient(app)
    response = client.get("/test", headers={"X-Workspace": "ws1", "X-API-Key": "key1"})
    assert response.json()["key"] == "ws1|key1"

    response = client.get("/test", headers={"X-Workspace": "ws2", "X-API-Key": "key1"})
    assert response.json()["key"] == "ws2|key1"

    response = client.get("/test")
    assert response.json()["key"] == "default|anonymous"


# ---------------------------------------------------------------------------
# Storage quota tests
# ---------------------------------------------------------------------------


def test_workspace_storage_used_bytes_empty():
    """Empty workspace reports 0 bytes."""
    with get_session() as session:
        ensure_workspace(session, "test-ws")
        used = workspace_storage_used_bytes(session, "test-ws")
        assert used == 0


def test_workspace_storage_used_bytes_counts_active():
    """Sum of active (non-deleted) document sizes."""
    with get_session() as session:
        ws = ensure_workspace(session, "test-ws")
        doc1 = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=1000,
            sha256="a" * 64,
            status="uploaded",
        )
        doc2 = Document(
            id="doc_2",
            workspace_id=ws.id,
            display_name="doc2.pdf",
            mime_type="application/pdf",
            file_size_bytes=2000,
            sha256="b" * 64,
            status="uploaded",
        )
        session.add(doc1)
        session.add(doc2)
        session.flush()
        used = workspace_storage_used_bytes(session, "test-ws")
        assert used == 3000


def test_workspace_storage_used_bytes_excludes_deleted():
    """Deleted documents are not counted."""
    from datetime import datetime, timezone

    with get_session() as session:
        ws = ensure_workspace(session, "test-ws")
        doc1 = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=1000,
            sha256="a" * 64,
            status="uploaded",
        )
        doc2 = Document(
            id="doc_2",
            workspace_id=ws.id,
            display_name="doc2.pdf",
            mime_type="application/pdf",
            file_size_bytes=2000,
            sha256="b" * 64,
            status="deleted",
            deleted_at=datetime.now(timezone.utc),
        )
        session.add(doc1)
        session.add(doc2)
        session.flush()
        used = workspace_storage_used_bytes(session, "test-ws")
        assert used == 1000


def test_check_storage_quota_unlimited():
    """quota_bytes <= 0 means unlimited."""
    with get_session() as session:
        ensure_workspace(session, "test-ws")
        check_storage_quota(session, "test-ws", 999999999, quota_bytes=0)


def test_check_storage_quota_allows_under():
    """Incoming that keeps total under quota is allowed."""
    with get_session() as session:
        ws = ensure_workspace(session, "test-ws")
        doc = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=500,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc)
        session.flush()
        check_storage_quota(session, "test-ws", 400, quota_bytes=1000)


def test_check_storage_quota_allows_exact():
    """Incoming that brings total to exactly quota is allowed."""
    with get_session() as session:
        ws = ensure_workspace(session, "test-ws")
        doc = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=500,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc)
        session.flush()
        check_storage_quota(session, "test-ws", 500, quota_bytes=1000)


def test_check_storage_quota_blocks_over():
    """Incoming that would exceed quota raises StorageQuotaExceeded."""
    with get_session() as session:
        ws = ensure_workspace(session, "test-ws")
        doc = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=500,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc)
        session.flush()
        with pytest.raises(StorageQuotaExceeded) as exc:
            check_storage_quota(session, "test-ws", 600, quota_bytes=1000)
        assert exc.value.status_code == 507
        assert exc.value.code == "STORAGE_QUOTA_EXCEEDED"
        assert exc.value.details["used_bytes"] == 500
        assert exc.value.details["quota_bytes"] == 1000
        assert exc.value.details["incoming_bytes"] == 600


# ---------------------------------------------------------------------------
# Integration tests: FastAPI dependency
# ---------------------------------------------------------------------------


def test_rate_limit_dependency_allows(monkeypatch):
    """Dependency allows requests under the limit."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "10")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.get("/test")
    def test_endpoint(decision=Depends(require_rate_limit)):
        return {"allowed": True, "remaining": decision.remaining}

    client = TestClient(app)
    response = client.get("/test", headers={"X-Workspace": "ws1", "X-API-Key": "key1"})
    assert response.status_code == 200
    assert response.json()["allowed"] is True


def test_rate_limit_dependency_blocks(monkeypatch):
    """Dependency returns 429 RATE_LIMITED when limit exceeded."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "3")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.get("/test")
    def test_endpoint(decision=Depends(require_rate_limit)):
        return {"allowed": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "key1"}

    for _ in range(3):
        response = client.get("/test", headers=headers)
        assert response.status_code == 200

    response = client.get("/test", headers=headers)
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "RATE_LIMITED"
    assert "Retry-After" in response.headers
    assert int(response.headers["Retry-After"]) >= 1


def test_storage_quota_dependency_allows(monkeypatch):
    """Dependency allows requests under quota."""
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "10000")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.post("/test")
    def test_endpoint(incoming=Depends(require_storage_quota)):
        return {"allowed": True, "incoming": incoming}

    client = TestClient(app)
    response = client.post(
        "/test",
        content=b"x" * 100,
        headers={"X-Workspace": "ws1"},
    )
    assert response.status_code == 200
    assert response.json()["allowed"] is True


def test_storage_quota_dependency_blocks(monkeypatch):
    """Dependency returns 507 STORAGE_QUOTA_EXCEEDED when quota exceeded."""
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "1000")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws1")
        doc = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=800,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc)

    app = FastAPI()
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)

    @app.post("/test")
    def test_endpoint(incoming=Depends(require_storage_quota)):
        return {"allowed": True}

    client = TestClient(app)
    response = client.post(
        "/test",
        content=b"x" * 300,
        headers={"X-Workspace": "ws1"},
    )
    assert response.status_code == 507
    body = response.json()
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert body["details"]["used_bytes"] == 800
    assert body["details"]["quota_bytes"] == 1000
    assert body["details"]["incoming_bytes"] == 300


# ---------------------------------------------------------------------------
# Integration tests: Middleware
# ---------------------------------------------------------------------------


def test_rate_limit_middleware(monkeypatch):
    """Middleware enforces rate limit and returns envelope."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "2")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)
    app.add_exception_handler(Exception, envelope_exception_handler)

    @app.get("/test")
    def test_endpoint():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "key1"}

    for _ in range(2):
        response = client.get("/test", headers=headers)
        assert response.status_code == 200
        assert "X-RateLimit-Limit" in response.headers
        assert "X-RateLimit-Remaining" in response.headers

    response = client.get("/test", headers=headers)
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "RATE_LIMITED"
    assert "request_id" in body


def test_storage_quota_middleware(monkeypatch):
    """Middleware blocks uploads that would exceed quota."""
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "500")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws = ensure_workspace(session, "ws1")
        doc = Document(
            id="doc_1",
            workspace_id=ws.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=400,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc)

    app = FastAPI()
    app.add_middleware(StorageQuotaMiddleware)
    app.add_exception_handler(Exception, envelope_exception_handler)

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
    assert body["code"] == "STORAGE_QUOTA_EXCEEDED"


def test_install_rate_limiting(monkeypatch):
    """install_rate_limiting attaches both middlewares and handler."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "1000")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    install_rate_limiting(app)

    @app.get("/test")
    def test_endpoint():
        return {"ok": True}

    @app.post("/upload")
    def upload():
        return {"ok": True}

    client = TestClient(app)

    headers = {"X-Workspace": "ws1", "X-API-Key": "key1"}
    response = client.get("/test", headers=headers)
    assert response.status_code == 200

    response = client.get("/test", headers=headers)
    assert response.status_code == 429
    assert response.json()["code"] == "RATE_LIMITED"


def test_workspace_isolation_rate_limit(monkeypatch):
    """Different workspaces have independent rate limits."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "2")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)
    app.add_exception_handler(Exception, envelope_exception_handler)

    @app.get("/test")
    def test_endpoint():
        return {"ok": True}

    client = TestClient(app)

    for _ in range(2):
        response = client.get("/test", headers={"X-Workspace": "ws1", "X-API-Key": "key1"})
        assert response.status_code == 200

    response = client.get("/test", headers={"X-Workspace": "ws1", "X-API-Key": "key1"})
    assert response.status_code == 429

    response = client.get("/test", headers={"X-Workspace": "ws2", "X-API-Key": "key1"})
    assert response.status_code == 200


def test_workspace_isolation_storage_quota(monkeypatch):
    """Different workspaces have independent storage quotas."""
    monkeypatch.setenv("OPENDOC_STORAGE_QUOTA_BYTES", "500")

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    with get_session() as session:
        ws1 = ensure_workspace(session, "ws1")
        doc1 = Document(
            id="doc_1",
            workspace_id=ws1.id,
            display_name="doc1.pdf",
            mime_type="application/pdf",
            file_size_bytes=400,
            sha256="a" * 64,
            status="uploaded",
        )
        session.add(doc1)

        ws2 = ensure_workspace(session, "ws2")
        doc2 = Document(
            id="doc_2",
            workspace_id=ws2.id,
            display_name="doc2.pdf",
            mime_type="application/pdf",
            file_size_bytes=100,
            sha256="b" * 64,
            status="uploaded",
        )
        session.add(doc2)

    app = FastAPI()
    app.add_middleware(StorageQuotaMiddleware)
    app.add_exception_handler(Exception, envelope_exception_handler)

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

    response = client.post(
        "/upload",
        content=b"x" * 200,
        headers={"X-Workspace": "ws2", "Content-Length": "200"},
    )
    assert response.status_code == 200
