"""API-key authentication and workspace extraction.

When the environment variable ``OPENDOC_API_KEY`` is set, every request must
carry a matching ``X-API-Key`` header; otherwise the request is rejected with
HTTP 401. When the variable is unset, the API is open (local / self-host mode).

The ``X-Workspace`` header (default ``"default"``) is always extracted into
``request.state.workspace`` so downstream handlers can scope their work.

Two integration shapes are provided:

* :func:`require_api_key` -- a FastAPI ``Depends`` callable.
* :class:`ApiKeyMiddleware` -- an ASGI/Starlette middleware for app-wide use.
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import HTTPException, Request, Security
from fastapi.security.api_key import APIKeyHeader
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

API_KEY_ENV = "OPENDOC_API_KEY"
API_KEY_HEADER_NAME = "X-API-Key"
WORKSPACE_HEADER_NAME = "X-Workspace"
DEFAULT_WORKSPACE = "default"


def _configured_api_key() -> Optional[str]:
    """Return the configured API key, or ``None`` when auth is disabled."""
    value = os.environ.get(API_KEY_ENV, "").strip()
    return value or None


def _workspace_from_request(request: Request) -> str:
    """Extract workspace from the ``X-Workspace`` header, defaulting to 'default'."""
    header_value = request.headers.get(WORKSPACE_HEADER_NAME)
    workspace = (header_value or "").strip()
    return workspace or DEFAULT_WORKSPACE


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

_api_key_header = APIKeyHeader(name=API_KEY_HEADER_NAME, auto_error=False)


async def require_api_key(request: Request, api_key: Optional[str] = Security(_api_key_header)) -> str:
    """FastAPI dependency that enforces the API key and sets ``request.state.workspace``.

    Returns the resolved workspace name so handlers can use it directly.
    """
    configured = _configured_api_key()
    if configured is not None:
        if not api_key or api_key != configured:
            raise HTTPException(status_code=401, detail="invalid_or_missing_api_key")
    workspace = _workspace_from_request(request)
    request.state.workspace = workspace
    return workspace


# ---------------------------------------------------------------------------
# ASGI / Starlette middleware
# ---------------------------------------------------------------------------

class ApiKeyMiddleware(BaseHTTPMiddleware):
    """ASGI middleware that enforces the API key and populates ``request.state.workspace``.

    Attach to a FastAPI/Starlette app with ``app.add_middleware(ApiKeyMiddleware)``.
    """

    async def dispatch(self, request: Request, call_next):
        configured = _configured_api_key()
        if configured is not None:
            provided = request.headers.get(API_KEY_HEADER_NAME, "")
            if not provided or provided != configured:
                return JSONResponse(
                    status_code=401,
                    content={
                        "code": "UNAUTHORIZED",
                        "message": "invalid_or_missing_api_key",
                        "request_id": request.headers.get("x-request-id", ""),
                        "details": {},
                    },
                )
        request.state.workspace = _workspace_from_request(request)
        return await call_next(request)
