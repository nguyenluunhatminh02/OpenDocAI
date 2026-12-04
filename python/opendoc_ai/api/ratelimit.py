"""Sliding-window rate limiting and per-workspace storage quota (Master Plan §17.2).

Two reusable integration shapes, mirroring ``opendoc_ai.api.auth``:

* FastAPI dependencies: :func:`require_rate_limit`, :func:`require_storage_quota`.
* Starlette middlewares: :class:`RateLimitMiddleware`, :class:`StorageQuotaMiddleware`.
* :func:`install_rate_limiting` attaches both middlewares plus the shared
  envelope exception handler in one call (``api/app.py`` stays untouched).

Failures use the control-plane error envelope
(``code`` / ``message`` / ``request_id`` / ``details``):

* HTTP 429 ``RATE_LIMITED`` with a ``Retry-After`` header.
* HTTP 507 ``STORAGE_QUOTA_EXCEEDED``.

Settings (``0`` disables the limit, i.e. unlimited):
``OPENDOC_RATE_LIMIT_PER_MINUTE``, ``OPENDOC_STORAGE_QUOTA_BYTES``.
"""

from __future__ import annotations

import math
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import func, select
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from opendoc_ai.api.auth import (
    API_KEY_HEADER_NAME,
    DEFAULT_WORKSPACE,
    WORKSPACE_HEADER_NAME,
)
from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session
from opendoc_ai.db.models import Document, Workspace

RATE_LIMITED_CODE = "RATE_LIMITED"
STORAGE_QUOTA_EXCEEDED_CODE = "STORAGE_QUOTA_EXCEEDED"
DEFAULT_WINDOW_SECONDS = 60.0


# ---------------------------------------------------------------------------
# Error envelope + exceptions
# ---------------------------------------------------------------------------


def request_id_of(request: Request) -> str:
    """Client-supplied ``x-request-id`` or a generated ``req_`` id."""
    return request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"


def error_envelope(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    *,
    details: dict | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Control-plane error envelope, matching ``api/app.py``'s ``_error``."""
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "request_id": request_id, "details": details or {}},
        headers=headers,
    )


class CodeHTTPException(HTTPException):
    """HTTPException carrying an envelope ``code``/``message``/``details``."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=code, headers=headers)
        self.code = code
        self.message = message
        self.details = details or {}


class RateLimitExceeded(CodeHTTPException):
    """HTTP 429 with envelope code ``RATE_LIMITED`` and ``Retry-After``."""

    def __init__(self, *, retry_after_seconds: float, limit_per_minute: int) -> None:
        retry = max(1, int(math.ceil(retry_after_seconds)))
        super().__init__(
            429,
            RATE_LIMITED_CODE,
            "rate limit exceeded",
            details={
                "limit_per_minute": limit_per_minute,
                "window_seconds": DEFAULT_WINDOW_SECONDS,
                "retry_after_seconds": retry,
            },
            headers={"Retry-After": str(retry)},
        )
        self.retry_after = retry


class StorageQuotaExceeded(CodeHTTPException):
    """HTTP 507 with envelope code ``STORAGE_QUOTA_EXCEEDED``."""

    def __init__(self, *, used_bytes: int, quota_bytes: int, incoming_bytes: int) -> None:
        super().__init__(
            507,
            STORAGE_QUOTA_EXCEEDED_CODE,
            "storage quota exceeded",
            details={
                "used_bytes": used_bytes,
                "quota_bytes": quota_bytes,
                "incoming_bytes": incoming_bytes,
            },
        )


async def envelope_exception_handler(request: Request, exc: CodeHTTPException) -> JSONResponse:
    """Render any :class:`CodeHTTPException` as the standard error envelope."""
    return error_envelope(
        exc.status_code,
        exc.code,
        exc.message,
        request_id_of(request),
        details=exc.details,
        headers=exc.headers,
    )


def install_rate_limiting(app: FastAPI) -> None:
    """Attach rate-limit + storage-quota middlewares and the envelope handler."""
    app.add_middleware(StorageQuotaMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_exception_handler(CodeHTTPException, envelope_exception_handler)


# ---------------------------------------------------------------------------
# Sliding-window rate limiter
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit_per_minute: int
    remaining: int
    retry_after_seconds: float


class SlidingWindowRateLimiter:
    """In-memory sliding-window counter keyed by workspace + API key.

    ``limit_per_minute <= 0`` disables limiting (unlimited). Timestamps older
    than ``window_seconds`` are dropped on every ``hit``; denied requests are
    not recorded.
    """

    def __init__(
        self,
        limit_per_minute: int,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.limit = int(limit_per_minute)
        self.window_seconds = float(window_seconds)
        self._clock = clock or time.monotonic
        self._buckets: dict[str, deque[float]] = {}

    def hit(self, key: str) -> RateLimitDecision:
        if self.limit <= 0:
            return RateLimitDecision(True, self.limit, 0, 0.0)

        now = self._clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = deque()
            self._buckets[key] = bucket

        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= self.limit:
            retry_after = max(0.0, bucket[0] + self.window_seconds - now)
            return RateLimitDecision(False, self.limit, 0, retry_after)

        bucket.append(now)
        remaining = max(0, self.limit - len(bucket))
        return RateLimitDecision(True, self.limit, remaining, 0.0)

    def reset(self) -> None:
        self._buckets.clear()


@lru_cache(maxsize=8)
def _limiter_for(limit_per_minute: int) -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter(limit_per_minute)


def get_rate_limiter(limit_per_minute: int | None = None) -> SlidingWindowRateLimiter:
    """Process-wide limiter for the configured (or given) per-minute limit."""
    if limit_per_minute is None:
        limit_per_minute = get_settings().rate_limit_per_minute
    return _limiter_for(int(limit_per_minute))


def reset_rate_limiters() -> None:
    """Drop all cached limiters and their hit history (test isolation)."""
    _limiter_for.cache_clear()


def bucket_key(request: Request) -> str:
    """Rate-limit bucket identity: workspace + API key."""
    workspace = (request.headers.get(WORKSPACE_HEADER_NAME) or "").strip() or DEFAULT_WORKSPACE
    api_key = (request.headers.get(API_KEY_HEADER_NAME) or "").strip() or "anonymous"
    return f"{workspace}|{api_key}"


def _enforce_rate_limit(request: Request, limiter: SlidingWindowRateLimiter | None) -> RateLimitDecision:
    lim = limiter if limiter is not None else get_rate_limiter()
    decision = lim.hit(bucket_key(request))
    if not decision.allowed:
        raise RateLimitExceeded(
            retry_after_seconds=decision.retry_after_seconds,
            limit_per_minute=decision.limit_per_minute,
        )
    request.state.rate_limit = decision
    return decision


async def require_rate_limit(request: Request) -> RateLimitDecision:
    """FastAPI dependency using the process-wide settings-driven limiter."""
    return _enforce_rate_limit(request, None)


def rate_limit_dependency(
    limiter: SlidingWindowRateLimiter | None = None,
) -> Callable:
    """Factory binding a dependency to a specific limiter instance."""

    async def dependency(request: Request) -> RateLimitDecision:
        return _enforce_rate_limit(request, limiter)

    return dependency


def _rate_limit_response(request: Request, decision: RateLimitDecision) -> JSONResponse:
    retry = max(1, int(math.ceil(decision.retry_after_seconds)))
    return error_envelope(
        429,
        RATE_LIMITED_CODE,
        "rate limit exceeded",
        request_id_of(request),
        details={
            "limit_per_minute": decision.limit_per_minute,
            "window_seconds": DEFAULT_WINDOW_SECONDS,
            "retry_after_seconds": retry,
        },
        headers={
            "Retry-After": str(retry),
            "X-RateLimit-Limit": str(decision.limit_per_minute),
            "X-RateLimit-Remaining": "0",
        },
    )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Sliding-window rate limit per workspace/API key, 429 ``RATE_LIMITED``."""

    def __init__(self, app, limiter: SlidingWindowRateLimiter | None = None) -> None:
        super().__init__(app)
        self._limiter = limiter

    async def dispatch(self, request: Request, call_next):
        limiter = self._limiter if self._limiter is not None else get_rate_limiter()
        decision = limiter.hit(bucket_key(request))
        if not decision.allowed:
            return _rate_limit_response(request, decision)
        request.state.rate_limit = decision
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(decision.limit_per_minute)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        return response


# ---------------------------------------------------------------------------
# Per-workspace storage quota
# ---------------------------------------------------------------------------


def workspace_storage_used_bytes(session, workspace_name: str) -> int:
    """Sum of active (non-deleted) document sizes for a workspace. Read-only."""
    ws = session.scalar(select(Workspace).where(Workspace.name == workspace_name))
    if ws is None:
        return 0
    total = session.scalar(
        select(func.coalesce(func.sum(Document.file_size_bytes), 0)).where(
            Document.workspace_id == ws.id,
            Document.deleted_at.is_(None),
        )
    )
    return int(total or 0)


def check_storage_quota(
    session,
    workspace_name: str,
    incoming_bytes: int,
    quota_bytes: int | None = None,
) -> None:
    """Raise :class:`StorageQuotaExceeded` when used + incoming exceeds quota.

    ``quota_bytes <= 0`` (or ``None`` → settings) means unlimited.
    """
    if quota_bytes is None:
        quota_bytes = get_settings().storage_quota_bytes
    if quota_bytes <= 0:
        return
    incoming = max(0, int(incoming_bytes))
    used = workspace_storage_used_bytes(session, workspace_name)
    if used + incoming > quota_bytes:
        raise StorageQuotaExceeded(
            used_bytes=used,
            quota_bytes=int(quota_bytes),
            incoming_bytes=incoming,
        )


def enforce_storage_quota(
    workspace_name: str,
    incoming_bytes: int,
    quota_bytes: int | None = None,
) -> None:
    """Open a session and enforce the quota (call after reading upload bytes)."""
    with get_session() as session:
        check_storage_quota(session, workspace_name, incoming_bytes, quota_bytes)


def _workspace_of(request: Request) -> str:
    workspace = getattr(request.state, "workspace", None)
    if workspace:
        return str(workspace)
    return (request.headers.get(WORKSPACE_HEADER_NAME) or "").strip() or DEFAULT_WORKSPACE


def _incoming_bytes(request: Request) -> int:
    raw = (request.headers.get("content-length") or "").strip()
    return int(raw) if raw.isdigit() else 0


async def require_storage_quota(request: Request) -> int:
    """FastAPI dependency blocking requests whose ``Content-Length`` would
    push the workspace over ``OPENDOC_STORAGE_QUOTA_BYTES``.

    Requests without a usable ``Content-Length`` pass here; callers that know
    the exact size should call :func:`enforce_storage_quota` after reading.
    """
    settings = get_settings()
    if settings.storage_quota_bytes <= 0:
        return 0
    incoming = _incoming_bytes(request)
    if incoming <= 0:
        return 0
    with get_session() as session:
        check_storage_quota(session, _workspace_of(request), incoming, settings.storage_quota_bytes)
    return incoming


class StorageQuotaMiddleware(BaseHTTPMiddleware):
    """Blocks body-bearing requests whose ``Content-Length`` would exceed
    the workspace quota (envelope code ``STORAGE_QUOTA_EXCEEDED``)."""

    async def dispatch(self, request: Request, call_next):
        quota = get_settings().storage_quota_bytes
        if quota > 0 and request.method in ("POST", "PUT", "PATCH"):
            incoming = _incoming_bytes(request)
            if incoming > 0:
                try:
                    with get_session() as session:
                        check_storage_quota(session, _workspace_of(request), incoming, quota)
                except CodeHTTPException as exc:
                    return error_envelope(
                        exc.status_code,
                        exc.code,
                        exc.message,
                        request_id_of(request),
                        details=exc.details,
                        headers=exc.headers,
                    )
        return await call_next(request)
