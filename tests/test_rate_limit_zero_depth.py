"""Depth tests for rate-limit-zero and related edge cases.

Complements ``test_ratelimit.py``, ``test_rate_limit_integration.py``, and
``test_metrics_and_unlimited_fixes.py`` with:

- empty / whitespace workspace and API-key headers (bucket_key fallback)
- Vietnamese unicode in workspace / API-key bucket keys (UTF-8 distinctness)
- boundary values: limit=1 (minimum positive), negative limits, limit=0
  (unlimited), very large limits, window_seconds edge cases
- feature-flag off: ``OPENDOC_RATE_LIMIT_ENABLED`` unset / false / 0 leaves
  the middleware uninstalled on the real app
- error envelope shape: 429 ``RATE_LIMITED`` with ``Retry-After``,
  ``X-RateLimit-Limit``, ``X-RateLimit-Remaining`` headers and the full
  control-plane envelope (``code`` / ``message`` / ``request_id`` / ``details``)
"""

from __future__ import annotations

import importlib
import unicodedata

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from opendoc_ai.api.ratelimit import (
    RATE_LIMITED_CODE,
    CodeHTTPException,
    RateLimitDecision,
    RateLimitExceeded,
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
    bucket_key,
    envelope_exception_handler,
    reset_rate_limiters,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Reset limiter caches between tests."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "0")
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    reset_rate_limiters()
    yield
    config.get_settings.cache_clear()
    reset_rate_limiters()


def _app_with_bucket_key() -> FastAPI:
    """Tiny app exposing the resolved bucket_key for header inspection."""

    app = FastAPI()

    @app.get("/key")
    def get_key(request: Request):
        return {"key": bucket_key(request)}

    return app


# ---------------------------------------------------------------------------
# Empty / whitespace input
# ---------------------------------------------------------------------------


def test_bucket_key_empty_workspace_falls_back_to_default():
    """Missing or empty X-Workspace collapses to 'default'."""
    client = TestClient(_app_with_bucket_key())

    resp = client.get("/key", headers={"X-Workspace": "", "X-API-Key": "k1"})
    assert resp.json()["key"] == "default|k1"

    resp = client.get("/key", headers={"X-API-Key": "k1"})
    assert resp.json()["key"] == "default|k1"


def test_bucket_key_whitespace_workspace_falls_back_to_default():
    """Whitespace-only X-Workspace is stripped and falls back to 'default'."""
    client = TestClient(_app_with_bucket_key())

    resp = client.get("/key", headers={"X-Workspace": "   ", "X-API-Key": "k1"})
    assert resp.json()["key"] == "default|k1"


def test_bucket_key_empty_api_key_falls_back_to_anonymous():
    """Missing or empty X-API-Key collapses to 'anonymous'."""
    client = TestClient(_app_with_bucket_key())

    resp = client.get("/key", headers={"X-Workspace": "ws1", "X-API-Key": ""})
    assert resp.json()["key"] == "ws1|anonymous"

    resp = client.get("/key", headers={"X-Workspace": "ws1"})
    assert resp.json()["key"] == "ws1|anonymous"


def test_bucket_key_both_empty_falls_back_to_defaults():
    """Both headers absent → 'default|anonymous'."""
    client = TestClient(_app_with_bucket_key())
    resp = client.get("/key")
    assert resp.json()["key"] == "default|anonymous"


def test_limiter_empty_string_key_is_valid_bucket():
    """An empty-string key still gets its own bucket (no crash, no sharing)."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=2, window_seconds=60.0)
    assert limiter.hit("").allowed is True
    assert limiter.hit("").allowed is True
    assert limiter.hit("").allowed is False
    # A different key is unaffected.
    assert limiter.hit("other").allowed is True


# ---------------------------------------------------------------------------
# Vietnamese unicode in bucket keys
# ---------------------------------------------------------------------------


def _request_with_headers(headers: list[tuple[bytes, bytes]]) -> Request:
    """Build a bare ASGI Request with raw byte headers (bypasses httpx ascii)."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/key",
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope, None)


def test_vietnamese_unicode_workspace_is_distinct_bucket():
    """Vietnamese workspace bytes produce a distinct bucket (UTF-8 preserved).

    Starlette decodes header bytes as latin-1, so UTF-8 Vietnamese bytes show
    up as mojibake — but the underlying bytes are preserved and the bucket is
    still distinct from ASCII names.
    """
    vn_ws = unicodedata.normalize("NFC", "workspace_tiếng_việt")
    req = _request_with_headers(
        [
            (b"x-workspace", vn_ws.encode("utf-8")),
            (b"x-api-key", b"k"),
        ]
    )
    key = bucket_key(req)
    # latin-1 view of the UTF-8 bytes (what Starlette hands back).
    expected_ws = vn_ws.encode("utf-8").decode("latin-1")
    assert key == f"{expected_ws}|k"
    # Distinct from an ASCII workspace with a similar name.
    other = _request_with_headers([(b"x-workspace", b"workspace_tinh_viet"), (b"x-api-key", b"k")])
    assert bucket_key(other) != key


def test_vietnamese_unicode_nfc_nfd_produce_distinct_raw_buckets():
    """NFC and NFD forms of the same Vietnamese string are distinct raw keys.

    The rate limiter does not normalize — it uses the raw header bytes. This
    test documents that behaviour: callers must normalize before sending if
    they want NFC/NFD equivalence.
    """
    vn = "tài_liệu"
    nfc = unicodedata.normalize("NFC", vn)
    nfd = unicodedata.normalize("NFD", vn)
    # NFC and NFD differ at the byte level for Vietnamese diacritics.
    assert nfc != nfd

    req_nfc = _request_with_headers([(b"x-workspace", nfc.encode("utf-8"))])
    req_nfd = _request_with_headers([(b"x-workspace", nfd.encode("utf-8"))])
    key_nfc = bucket_key(req_nfc)
    key_nfd = bucket_key(req_nfd)
    assert key_nfc != key_nfd
    # latin-1 view of each form's UTF-8 bytes.
    assert nfc.encode("utf-8").decode("latin-1") in key_nfc
    assert nfd.encode("utf-8").decode("latin-1") in key_nfd

    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0)
    # Each form gets its own bucket — both are allowed as the first hit.
    assert limiter.hit(key_nfc).allowed is True
    assert limiter.hit(key_nfd).allowed is True
    # Second hit on either form is denied (independent buckets).
    assert limiter.hit(key_nfc).allowed is False
    assert limiter.hit(key_nfd).allowed is False


def test_vietnamese_unicode_api_key_roundtrip():
    """Vietnamese API-key bytes survive the bucket_key round-trip."""
    vn_key = unicodedata.normalize("NFC", "khóa_bí_mật")
    req = _request_with_headers(
        [
            (b"x-workspace", b"ws"),
            (b"x-api-key", vn_key.encode("utf-8")),
        ]
    )
    key = bucket_key(req)
    # Starlette decodes header bytes as latin-1; the raw UTF-8 bytes of the
    # Vietnamese string are preserved (mojibake-safe round-trip of the bytes).
    assert key.startswith("ws|")
    # The decoded value equals latin-1 interpretation of the UTF-8 bytes.
    expected = vn_key.encode("utf-8").decode("latin-1")
    assert key == f"ws|{expected}"


def test_vietnamese_unicode_check_rate_unlimited():
    """Vietnamese workspace ids work with check_rate when rpm=0 (unlimited)."""
    from opendoc_ai.api.quota import check_rate, reset_rate_state

    import opendoc_ai.config as config

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "0")
        config.get_settings.cache_clear()
        reset_rate_state()
        ws = unicodedata.normalize("NFC", "workspace_tiếng_việt")
        for _ in range(50):
            assert check_rate(ws) is True
    finally:
        monkeypatch.undo()
        config.get_settings.cache_clear()
        reset_rate_state()


# ---------------------------------------------------------------------------
# Boundary values
# ---------------------------------------------------------------------------


def test_limiter_limit_1_allows_one_then_denies():
    """limit=1: first request allowed, second denied."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0)
    first = limiter.hit("k")
    assert first.allowed is True
    assert first.remaining == 0
    second = limiter.hit("k")
    assert second.allowed is False
    assert second.remaining == 0


def test_limiter_negative_limit_is_unlimited():
    """Negative limit is treated as unlimited (limit <= 0 short-circuit)."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=-5, window_seconds=60.0)
    for _ in range(200):
        d = limiter.hit("k")
        assert d.allowed is True
    # Decision carries the negative limit through for diagnostics.
    assert limiter.hit("k").limit_per_minute == -5


def test_limiter_zero_limit_returns_zero_remaining():
    """limit=0: allowed=True, remaining=0 (unlimited but no quota to report)."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=0, window_seconds=60.0)
    d = limiter.hit("k")
    assert d.allowed is True
    assert d.remaining == 0
    assert d.limit_per_minute == 0
    assert d.retry_after_seconds == 0.0


def test_limiter_very_large_limit_never_denies():
    """A very large limit allows many requests without denial."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=10_000, window_seconds=60.0)
    for _ in range(1000):
        assert limiter.hit("k").allowed is True


def test_limiter_window_seconds_zero_immediate_expiry():
    """window_seconds=0: every hit's cutoff equals now, so old hits expire
    immediately — each hit is allowed because the bucket is emptied first."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=0.0)
    # With window=0, cutoff = now - 0 = now; bucket[0] <= cutoff is true for
    # any prior hit at the same timestamp, so the bucket is always empty.
    for _ in range(5):
        assert limiter.hit("k").allowed is True


def test_limiter_decision_is_frozen_dataclass():
    """RateLimitDecision is immutable (frozen dataclass)."""
    d = RateLimitDecision(True, 10, 5, 0.0)
    with pytest.raises(AttributeError):
        d.allowed = False  # type: ignore[misc]


def test_limiter_reset_clears_all_buckets():
    """reset() drops all hit history."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0)
    assert limiter.hit("k").allowed is True
    assert limiter.hit("k").allowed is False
    limiter.reset()
    assert limiter.hit("k").allowed is True


# ---------------------------------------------------------------------------
# Feature-flag off: OPENDOC_RATE_LIMIT_ENABLED
# ---------------------------------------------------------------------------


def _reload_app():
    """Clear settings cache and reload api.app (rebinds middleware stack)."""
    import opendoc_ai.api.app as api_app
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    importlib.reload(api_app)
    return api_app


def test_feature_flag_off_by_default_no_rate_limit_middleware(monkeypatch):
    """OPENDOC_RATE_LIMIT_ENABLED unset → RateLimitMiddleware not installed."""
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_ENABLED", raising=False)
    api_app = _reload_app()

    classes = [m.cls for m in api_app.app.user_middleware]
    assert RateLimitMiddleware not in classes


def test_feature_flag_false_no_rate_limit_middleware(monkeypatch):
    """OPENDOC_RATE_LIMIT_ENABLED=false → RateLimitMiddleware not installed."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_ENABLED", "false")
    api_app = _reload_app()

    classes = [m.cls for m in api_app.app.user_middleware]
    assert RateLimitMiddleware not in classes


def test_feature_flag_zero_no_rate_limit_middleware(monkeypatch):
    """OPENDOC_RATE_LIMIT_ENABLED=0 → RateLimitMiddleware not installed."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_ENABLED", "0")
    api_app = _reload_app()

    classes = [m.cls for m in api_app.app.user_middleware]
    assert RateLimitMiddleware not in classes


def test_feature_flag_on_installs_rate_limit_middleware(monkeypatch):
    """OPENDOC_RATE_LIMIT_ENABLED=true → RateLimitMiddleware is installed."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "5")
    api_app = _reload_app()

    classes = [m.cls for m in api_app.app.user_middleware]
    assert RateLimitMiddleware in classes


def test_feature_flag_on_with_limit_zero_allows_all(monkeypatch):
    """Flag on + limit=0 → middleware installed but every request passes."""
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_PER_MINUTE", "0")
    api_app = _reload_app()

    client = TestClient(api_app.app)
    for _ in range(50):
        resp = client.get("/healthz")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Error envelope shape
# ---------------------------------------------------------------------------


def test_429_envelope_has_all_required_fields():
    """429 RATE_LIMITED envelope: code, message, request_id, details."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "k1", "x-request-id": "req_test123"}

    # First request passes.
    first = client.get("/ping", headers=headers)
    assert first.status_code == 200

    # Second request is rate-limited.
    blocked = client.get("/ping", headers=headers)
    assert blocked.status_code == 429
    body = blocked.json()

    # Control-plane envelope fields.
    assert body["code"] == RATE_LIMITED_CODE
    assert body["message"] == "rate limit exceeded"
    assert body["request_id"] == "req_test123"
    assert isinstance(body["details"], dict)

    # Details sub-fields.
    assert body["details"]["limit_per_minute"] == 1
    assert body["details"]["window_seconds"] == 60.0
    assert "retry_after_seconds" in body["details"]
    assert isinstance(body["details"]["retry_after_seconds"], int)
    assert body["details"]["retry_after_seconds"] >= 1


def test_429_response_has_retry_after_header():
    """429 response includes a Retry-After header (seconds, >= 1)."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=1, window_seconds=60.0)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "k1"}

    client.get("/ping", headers=headers)
    blocked = client.get("/ping", headers=headers)
    assert blocked.status_code == 429
    retry_after = blocked.headers.get("Retry-After")
    assert retry_after is not None
    assert int(retry_after) >= 1


def test_429_response_has_ratelimit_headers():
    """429 response includes X-RateLimit-Limit and X-RateLimit-Remaining."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=2, window_seconds=60.0)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "k1"}

    client.get("/ping", headers=headers)
    client.get("/ping", headers=headers)
    blocked = client.get("/ping", headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers["X-RateLimit-Limit"] == "2"
    assert blocked.headers["X-RateLimit-Remaining"] == "0"


def test_200_response_has_ratelimit_headers():
    """Successful response includes X-RateLimit-Limit and X-RateLimit-Remaining."""
    limiter = SlidingWindowRateLimiter(limit_per_minute=5, window_seconds=60.0)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    headers = {"X-Workspace": "ws1", "X-API-Key": "k1"}

    resp = client.get("/ping", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["X-RateLimit-Limit"] == "5"
    assert resp.headers["X-RateLimit-Remaining"] == "4"


def test_rate_limit_exceeded_exception_carries_retry_after():
    """RateLimitExceeded exception has retry_after attribute and Retry-After header."""
    exc = RateLimitExceeded(retry_after_seconds=12.5, limit_per_minute=10)
    assert exc.status_code == 429
    assert exc.code == RATE_LIMITED_CODE
    assert exc.retry_after == 13  # ceil(12.5)
    assert exc.headers["Retry-After"] == "13"
    assert exc.details["limit_per_minute"] == 10
    assert exc.details["window_seconds"] == 60.0
    assert exc.details["retry_after_seconds"] == 13


def test_envelope_exception_handler_renders_full_shape():
    """envelope_exception_handler renders code/message/request_id/details."""
    import asyncio
    import json

    from starlette.requests import Request

    exc = RateLimitExceeded(retry_after_seconds=5.0, limit_per_minute=3)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/test",
        "headers": [(b"x-request-id", b"req_handler_test")],
        "query_string": b"",
    }
    response = asyncio.run(envelope_exception_handler(Request(scope, None), exc))
    assert response.status_code == 429

    body = json.loads(response.body)
    assert body["code"] == RATE_LIMITED_CODE
    assert body["message"] == "rate limit exceeded"
    assert body["request_id"] == "req_handler_test"
    assert body["details"]["limit_per_minute"] == 3
    assert response.headers["Retry-After"] == "5"
