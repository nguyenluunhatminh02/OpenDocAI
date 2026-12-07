"""API-key authentication and workspace extraction.

When the environment variable ``OPENDOC_API_KEY`` is set, every request must
carry a matching ``X-API-Key`` header (or a key bound in
``OPENDOC_API_KEYS``); otherwise the request is rejected with HTTP 401.
When the variable is unset, the API is open (local / self-host mode).

When auth is enabled, ``request.state.workspace`` / ``request.state.principal``
are set from the resolved :class:`~opendoc_ai.api.authz.Principal` — never
from the client-supplied ``X-Workspace`` header. The header is only honoured
when auth is disabled (``request.state.workspace`` then defaults to
``"default"``).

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

from opendoc_ai.api.authz import resolve_workspace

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
        # CORS preflights never carry X-API-Key. CORSMiddleware is normally
        # outermost and short-circuits these, but keep this bypass so the
        # middleware is safe standalone too. Never applies to GET/POST.
        if request.method == "OPTIONS":
            request.state.workspace = _workspace_from_request(request)
            return await call_next(request)
        configured = _configured_api_key()
        if configured is not None:
            # Auth is on: resolve the principal (key validation + workspace
            # binding) and populate request.state from it. The client
            # X-Workspace header is never trusted for authorization.
            # resolve_workspace() rejects missing/unknown keys, and a global
            # key that is not bound in a non-empty OPENDOC_API_KEYS registry,
            # with 401.  When OPENDOC_API_KEYS is empty/unset the single
            # OPENDOC_API_KEY is accepted as the whole registry.
            try:
                principal = resolve_workspace(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={
                        "code": "UNAUTHORIZED" if exc.status_code == 401 else "FORBIDDEN",
                        "message": str(exc.detail),
                        "request_id": request.headers.get("x-request-id", ""),
                        "details": {},
                    },
                )
            request.state.workspace = principal.workspace
            request.state.principal = principal
        else:
            # Auth disabled (local / self-host mode): honour X-Workspace.
            request.state.workspace = _workspace_from_request(request)
        return await call_next(request)
