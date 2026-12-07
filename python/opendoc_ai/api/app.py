"""FastAPI control plane (Master Plan §13).

Endpoints are workspace-scoped via the authenticated principal's workspace
(authz.require_authorization). When ``OPENDOC_API_KEY`` is set the workspace
comes from the ``X-API-Key`` → ``OPENDOC_API_KEYS`` binding; the client
supplied ``X-Workspace`` header is only honoured when auth is disabled
(local / self-host mode).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from opendoc_ai.api.authz import Principal, require_authorization
from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import (
    Document,
    DocumentClassification,
    DocumentVersion,
    ProcessingRun,
    UploadSession,
)
from opendoc_ai.db.repository import (
    add_review_event,
    artifacts_for_run,
    ensure_workspace,
    get_document,
    get_run,
    is_run_document_deleted,
    latest_version,
    list_documents,
    list_runs,
)
from opendoc_ai.ingestion.validate import ValidationError, validate_upload
from opendoc_ai.storage.local import LocalObjectStore

try:
    from opendoc_ai.api.idempotency_store import IdempotencyStore
except Exception:  # pragma: no cover - optional module
    IdempotencyStore = None  # type: ignore[assignment]

try:
    from opendoc_ai.api.quota import QuotaExceeded, check_rate, enforce_quota
except Exception:  # pragma: no cover - optional module
    QuotaExceeded = None  # type: ignore[assignment]
    check_rate = None  # type: ignore[assignment]
    enforce_quota = None  # type: ignore[assignment]

try:
    from opendoc_ai.storage.presign import PresignError, presign_upload
except Exception:  # pragma: no cover - optional module
    PresignError = None  # type: ignore[assignment]
    presign_upload = None  # type: ignore[assignment]

try:
    from opendoc_ai.api.sse import router as sse_router
    _SSE_ROUTER = sse_router
except Exception:
    _SSE_ROUTER = None

try:
    from opendoc_ai.api.auth import ApiKeyMiddleware
    _AUTH_MIDDLEWARE = ApiKeyMiddleware
except Exception:
    _AUTH_MIDDLEWARE = None

try:
    from opendoc_ai.api.ratelimit import install_rate_limiting
    _INSTALL_RATE_LIMITING = install_rate_limiting
except Exception:
    _INSTALL_RATE_LIMITING = None

try:
    from opendoc_ai.api.audit import AuditMiddleware
    _AUDIT_MIDDLEWARE = AuditMiddleware
except Exception:
    _AUDIT_MIDDLEWARE = None

try:
    from opendoc_ai.api.metrics import MetricsMiddleware, router as metrics_router
    _METRICS_MIDDLEWARE = MetricsMiddleware
    _METRICS_ROUTER = metrics_router
except Exception:
    _METRICS_MIDDLEWARE = None
    _METRICS_ROUTER = None

try:
    from opendoc_ai.api.qa_routes import router as qa_router
    _QA_ROUTER = qa_router
except Exception:
    _QA_ROUTER = None

try:
    from opendoc_ai.api.rag_routes import router as rag_router
    _RAG_ROUTER = rag_router
except Exception:
    _RAG_ROUTER = None

try:
    from opendoc_ai.api.feedback_routes import router as feedback_router
    _FEEDBACK_ROUTER = feedback_router
except Exception:
    _FEEDBACK_ROUTER = None

try:
    from opendoc_ai.observability.tracing import start_span
except Exception:  # pragma: no cover - tracing module always imports
    from contextlib import contextmanager

    @contextmanager
    def start_span(name: str, **attributes):  # type: ignore[no-redef]
        yield None

_IDEMPOTENCY_CACHE: dict[str, dict] = {}


# ---------------------------------------------------------------------------
# Authorization dependencies (Master Plan §17.4).
#
# Workspace/role are resolved from the authenticated principal via
# authz.require_authorization — never from the client-supplied X-Workspace
# header when OPENDOC_API_KEY is set.  The header remains honoured only in
# dev/no-auth mode (OPENDOC_API_KEY unset), which resolve_workspace()
# handles.  One helper per action keeps the mapping explicit per route.
# ---------------------------------------------------------------------------


def _require_documents_read(request: Request) -> Principal:
    return require_authorization(request, "documents:read")


def _require_documents_write(request: Request) -> Principal:
    return require_authorization(request, "documents:write")


def _require_review_write(request: Request) -> Principal:
    return require_authorization(request, "review:write")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with get_session() as session:
        ensure_workspace(session)
    yield


app = FastAPI(title="OpenDoc AI", version="0.1.0", lifespan=lifespan)

if _SSE_ROUTER is not None:
    app.include_router(_SSE_ROUTER)

if _METRICS_ROUTER is not None:
    app.include_router(_METRICS_ROUTER)

if _METRICS_MIDDLEWARE is not None:
    app.add_middleware(_METRICS_MIDDLEWARE)

if _AUTH_MIDDLEWARE is not None and os.environ.get("OPENDOC_API_KEY", "").strip():
    app.add_middleware(_AUTH_MIDDLEWARE)

# Rate limiting + storage quota are opt-in via OPENDOC_RATE_LIMIT_ENABLED so
# tests and local single-user runs are unaffected by default.
if _INSTALL_RATE_LIMITING is not None and os.environ.get("OPENDOC_RATE_LIMIT_ENABLED", "").strip().lower() in (
    "1",
    "true",
    "yes",
):
    try:
        _INSTALL_RATE_LIMITING(app)
    except Exception:
        pass

# Audit logging of download/export/delete actions (append-only table). Opt-out
# via OPENDOC_AUDIT_ENABLED=false; enabled by default because it only records
# identifiers, never document content.
if _AUDIT_MIDDLEWARE is not None and os.environ.get("OPENDOC_AUDIT_ENABLED", "true").strip().lower() not in (
    "0",
    "false",
    "no",
):
    try:
        app.add_middleware(_AUDIT_MIDDLEWARE)
    except Exception:
        pass

# CORS must be registered LAST so it is the OUTERMOST middleware in
# Starlette's stack: preflight OPTIONS never carries X-API-Key, so if CORS
# ran inside ApiKey/rate-limit those preflights would 401. Origins come
# from settings (never "*"); credentials stay off (browser uses headers,
# not cookies).
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["X-Workspace", "X-API-Key", "Idempotency-Key", "Authorization", "Content-Type"],
)


def _store():
    """Return the configured object store (local/S3, optionally encrypted)."""
    from opendoc_ai.storage.factory import get_store

    return get_store()


def _idempotency_store() -> "IdempotencyStore | None":
    """Durable IdempotencyStore when the module is available, else None."""
    if IdempotencyStore is None:
        return None
    try:
        return IdempotencyStore(_store())
    except Exception:
        return None


def _idem_scope(workspace: str, request: Request, client_key: str) -> str:
    """Compose a cache key scoped to workspace + method + path + client key.

    The raw ``Idempotency-Key`` header alone would let one key replay a
    response across workspaces and across endpoints (upload vs reprocess);
    scoping here also scopes the durable store, which only hashes whatever
    key string it receives.
    """
    return f"{workspace}|{request.method}|{request.url.path}|{client_key}"


def _idem_ttl() -> float:
    return float(get_settings().idempotency_ttl_seconds)


def _idem_drop_expired(key: str) -> None:
    """Pop ``key`` from the in-process cache when its lease has expired."""
    entry = _IDEMPOTENCY_CACHE.get(key)
    if entry is None:
        return
    expires_at = entry.get("expires_at")
    if not isinstance(expires_at, (int, float)) or expires_at <= time.time():
        _IDEMPOTENCY_CACHE.pop(key, None)


def _idem_get(key: str) -> dict | None:
    """Look up a completed idempotent payload: durable store first, then cache."""
    if not key:
        return None
    store = _idempotency_store()
    if store is not None:
        try:
            cached = store.get(key)
            if cached is not None:
                # Warm the process-local cache so subsequent hits are cheap.
                _IDEMPOTENCY_CACHE[key] = {
                    "payload": cached,
                    "expires_at": time.time() + _idem_ttl(),
                }
                return cached
        except Exception:
            pass
    _idem_drop_expired(key)
    entry = _IDEMPOTENCY_CACHE.get(key)
    if entry is None:
        return None
    payload = entry.get("payload")
    return payload if isinstance(payload, dict) else None


def _idem_put(key: str, payload: dict) -> None:
    """Persist an idempotent response (in-process always; durable when possible)."""
    if not key:
        return
    _IDEMPOTENCY_CACHE[key] = {
        "payload": payload,
        "expires_at": time.time() + _idem_ttl(),
    }
    store = _idempotency_store()
    if store is not None:
        try:
            store.put(key, payload)
        except Exception:
            pass


def _idem_begin(key: str) -> tuple[str, dict | None]:
    """Atomically reserve ``key`` for this request.

    Returns one of:
      * ``("hit", payload)``    — a completed response already exists;
      * ``("busy", None)``      — another in-flight request holds the reservation;
      * ``("reserved", None)``  — caller owns the reservation and must either
        ``_idem_put`` the result or ``_idem_release`` on failure.

    Process-local cache is the fast path; after a durable miss the shared
    :class:`IdempotencyStore` is also reserved so a second replica sees
    in-progress and returns 409 instead of starting a duplicate request.
    """
    if not key:
        return "reserved", None
    cached = _idem_get(key)
    if cached is not None:
        return "hit", cached

    # Durable reservation (cross-replica). Best-effort: fall back to the
    # process-local path below when the store is unavailable or lacks begin().
    store = _idempotency_store()
    durable_status: str | None = None
    durable_payload: dict | None = None
    if store is not None:
        begin = getattr(store, "begin", None)
        if callable(begin):
            try:
                durable_status = begin(key)
            except Exception:
                durable_status = None
            if durable_status == "hit":
                # Completed payload appeared between get and begin.
                try:
                    durable_payload = store.get(key)
                except Exception:
                    durable_payload = None
                if isinstance(durable_payload, dict):
                    _IDEMPOTENCY_CACHE[key] = {
                        "payload": durable_payload,
                        "expires_at": time.time() + _idem_ttl(),
                    }
                    return "hit", durable_payload
                durable_status = None
            elif durable_status == "busy":
                # Mirror the durable reservation so this process also sees busy.
                _IDEMPOTENCY_CACHE.setdefault(
                    key,
                    {"in_progress": True, "expires_at": time.time() + _idem_ttl()},
                )
                return "busy", None

    durable_held = durable_status == "reserved"
    marker = {
        "in_progress": True,
        "expires_at": time.time() + _idem_ttl(),
        "durable": durable_held,
    }
    # setdefault is atomic under the GIL: the first caller inserts its marker
    # and sees it back (identity compare); a concurrent duplicate sees the
    # existing entry instead.
    existing = _IDEMPOTENCY_CACHE.setdefault(key, marker)
    if existing is marker:
        return "reserved", None
    # Lost the local race. An expired leftover is dropped and we retry once; a live
    # in-progress marker means busy, a completed payload means hit.
    expires_at = existing.get("expires_at")
    if not isinstance(expires_at, (int, float)) or expires_at <= time.time():
        _IDEMPOTENCY_CACHE.pop(key, None)
        marker = {
            "in_progress": True,
            "expires_at": time.time() + _idem_ttl(),
            "durable": durable_held,
        }
        existing = _IDEMPOTENCY_CACHE.setdefault(key, marker)
        if existing is marker:
            return "reserved", None

    # Local reservation not taken — hand back any durable claim we hold.
    if durable_held:
        _idem_durable_release(store, key)

    payload = existing.get("payload")
    if isinstance(payload, dict):
        return "hit", payload
    return "busy", None


def _idem_durable_release(store, key: str) -> None:
    """Best-effort release of a durable in-progress reservation."""
    if store is None or not key:
        return
    release = getattr(store, "release", None)
    if not callable(release):
        return
    try:
        release(key)
    except Exception:
        pass


def _idem_release(key: str) -> None:
    """Drop an in-progress reservation on an early-return/failure path.

    Only removes the entry when it is still an in-progress marker so a
    concurrent completion payload is never discarded. Also releases the
    durable reservation when this process took one.
    """
    if not key:
        return
    entry = _IDEMPOTENCY_CACHE.get(key)
    if entry is None or entry.get("in_progress") is not True:
        return
    held_durable = entry.get("durable") is True
    _IDEMPOTENCY_CACHE.pop(key, None)
    if held_durable:
        _idem_durable_release(_idempotency_store(), key)


def _check_workspace_rate(workspace: str, request_id: str) -> JSONResponse | None:
    """Sliding-window rate limit when ``OPENDOC_RATE_LIMIT_RPM`` is set.

    Returns a 429 envelope when the workspace is over budget, else None.
    Disabled (always allows) when the setting is None.
    """
    if check_rate is None:
        return None
    settings = get_settings()
    if settings.rate_limit_rpm is None:
        return None
    try:
        if not check_rate(workspace):
            return _error(
                429,
                "RATE_LIMITED",
                "Rate limit exceeded for this workspace.",
                request_id,
                {"rate_limit_rpm": settings.rate_limit_rpm},
            )
    except Exception:
        return None
    return None


def _enforce_upload_quota(session: Session, workspace: str, incoming_bytes: int, request_id: str) -> JSONResponse | None:
    """Per-workspace storage quota when ``OPENDOC_QUOTA_BYTES_PER_WORKSPACE`` is set.

    Returns a 507 envelope when the quota would be exceeded, else None.
    Disabled (always allows) when the setting is None.
    """
    if enforce_quota is None or QuotaExceeded is None:
        return None
    settings = get_settings()
    if settings.quota_bytes_per_workspace is None:
        return None
    try:
        ws = ensure_workspace(session, workspace)
        enforce_quota(session, ws.id, incoming_bytes)
    except QuotaExceeded as exc:
        return _error(
            507,
            "STORAGE_QUOTA_EXCEEDED",
            str(exc),
            request_id,
            {
                "used_bytes": exc.used_bytes,
                "quota_bytes": exc.quota_bytes,
                "incoming_bytes": exc.incoming_bytes,
            },
        )
    except Exception:
        return None
    return None


def _request_id(request: Request) -> str:
    return request.headers.get("x-request-id", f"req_{uuid.uuid4().hex[:12]}")


def _error(status: int, code: str, message: str, request_id: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request_id, "details": details or {}},
    )


def _content_length_too_large(request: Request, max_bytes: int) -> bool:
    """True when the declared ``Content-Length`` already exceeds ``max_bytes``.

    Absent or non-numeric ``Content-Length`` (e.g. chunked bodies) returns
    False so the caller falls through to a bounded streaming read. Mirrors
    ``api.ratelimit._incoming_bytes``. Multipart framing counts toward the
    declared length, so a file exactly at the limit may be rejected early —
    accepted as the cost of never buffering an oversized body.
    """
    raw = (request.headers.get("content-length") or "").strip()
    if not raw.isdigit():
        return False
    return int(raw) > max_bytes


async def _read_body_capped(request: Request, max_bytes: int) -> bytes | None:
    """Stream the request body, aborting as soon as ``max_bytes`` is exceeded.

    Returns ``None`` when the running total crosses the limit (caller must
    answer 413) — never accumulates more than ``max_bytes`` plus the chunk
    that crossed it. Returns the full body (``len <= max_bytes``) otherwise.
    """
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > max_bytes:
            return None
    return bytes(data)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    rid = _request_id(request)
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    code_map = {
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
        410: "DOCUMENT_DELETED",
        413: "FILE_TOO_LARGE",
        415: "UNSUPPORTED_FORMAT",
        422: "INVALID_INPUT",
        429: "RATE_LIMITED",
    }
    code = code_map.get(exc.status_code, "ERROR")
    if detail == "invalid_or_missing_api_key":
        code = "UNAUTHORIZED"
    elif detail == "document_not_found":
        code = "DOCUMENT_NOT_FOUND"
    elif detail == "document_deleted":
        code = "DOCUMENT_DELETED"
    elif detail == "run_not_found":
        code = "RUN_NOT_FOUND"
    elif detail == "page_not_found":
        code = "PAGE_NOT_FOUND"
    elif detail == "page_image_not_found":
        code = "PAGE_IMAGE_NOT_FOUND"
    elif detail.startswith("result_not_ready"):
        code = "RESULT_NOT_READY"
    elif detail == "export_not_ready":
        code = "EXPORT_NOT_READY"
    elif detail == "no_version":
        code = "NO_VERSION"
    return _error(exc.status_code, code, detail, rid)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    rid = _request_id(request)
    errors = []
    for err in exc.errors():
        errors.append({"loc": err.get("loc"), "msg": err.get("msg"), "type": err.get("type")})
    return _error(422, "VALIDATION_ERROR", "request_validation_failed", rid, {"errors": errors})


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    rid = _request_id(request)
    return _error(500, "INTERNAL_ERROR", "internal_server_error", rid)


def ssl_kwargs() -> dict[str, str]:
    """TLS kwargs for ``uvicorn.run`` when ``OPENDOC_TLS_*`` are both set.

    Usage (does **not** change the plain ``opendoc_ai.api.app:app`` entrypoint)::

        import uvicorn
        from opendoc_ai.api.app import app, ssl_kwargs
        uvicorn.run(app, host="0.0.0.0", port=8000, **ssl_kwargs())

    Or with the CLI (same env vars)::

        OPENDOC_TLS_CERTFILE=/path/dev.crt OPENDOC_TLS_KEYFILE=/path/dev.key \
          uvicorn opendoc_ai.api.app:app --ssl-certfile /path/dev.crt \
          --ssl-keyfile /path/dev.key

    Returns ``{}`` (plain HTTP) when either cert or key is unset.
    """
    from opendoc_ai.api.tls import build_ssl_kwargs

    return build_ssl_kwargs(get_settings())


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.post("/api/v1/documents", status_code=202)
async def upload_document(
    request: Request,
    file: UploadFile,
    principal: Principal = Depends(_require_documents_write),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    workspace = principal.workspace
    settings = get_settings()
    request_id = _request_id(request)

    idem_key = _idem_scope(workspace, request, idempotency_key) if idempotency_key else ""
    if idem_key:
        status, payload = _idem_begin(idem_key)
        if status == "hit":
            return JSONResponse(status_code=202, content=payload)
        if status == "busy":
            return _error(
                409,
                "idempotency_in_progress",
                "a request with this Idempotency-Key is already running",
                request_id,
            )

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        if idem_key:
            _idem_release(idem_key)
        return rate_err

    # Reject on the declared Content-Length before reading the body; multipart
    # framing counts toward it, so a file exactly at the limit may be rejected
    # early (accepted cost of never buffering an oversized upload).
    if _content_length_too_large(request, settings.max_upload_bytes):
        if idem_key:
            _idem_release(idem_key)
        return _error(413, "FILE_TOO_LARGE", "File exceeds the upload limit.", request_id)

    # Chunked read with a running counter: abort the moment we cross the limit
    # so an oversized file is never accumulated in RAM nor written to store.
    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data.extend(chunk)
        if len(data) > settings.max_upload_bytes:
            if idem_key:
                _idem_release(idem_key)
            return _error(413, "FILE_TOO_LARGE", "File exceeds the upload limit.", request_id)
    data = bytes(data)

    store = _store()
    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    dv_id = f"dv_{uuid.uuid4().hex[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:16]}"
    upload_id = f"upl_{uuid.uuid4().hex[:12]}"

    # §13.2 quarantine flow: write to quarantine/ first, then validate and promote.
    from opendoc_ai.storage.quarantine import generate_internal_key, promote_from_quarantine, QuarantineError

    quarantine_key = generate_internal_key(workspace, upload_id, file.filename or "upload")
    store.put(quarantine_key, data, content_type=file.content_type or "application/octet-stream")

    # Check quota BEFORE promote to avoid orphaning objects in validated/ on 507.
    with get_session() as session:
        quota_err = _enforce_upload_quota(session, workspace, len(data), request_id)
        if quota_err is not None:
            if idem_key:
                _idem_release(idem_key)
            return quota_err

    try:
        promoted = promote_from_quarantine(
            store,
            quarantine_key,
            workspace_id=workspace,
            document_id=doc_id,
            document_version_id=dv_id,
            filename=file.filename or "upload",
            declared_mime=file.content_type,
            max_bytes=settings.max_upload_bytes,
            max_pages=settings.max_pages,
        )
    except ValidationError as exc:
        if idem_key:
            _idem_release(idem_key)
        status = {
            "FILE_TOO_LARGE": 413,
            "UNSUPPORTED_FORMAT": 415,
            "INVALID_FILE": 422,
            "PASSWORD_PROTECTED": 422,
            "PAGE_LIMIT_EXCEEDED": 422,
            "DECOMPRESSION_BOMB": 413,
        }.get(exc.code, 422)
        return _error(status, exc.code, exc.message, request_id)
    except QuarantineError as exc:
        if idem_key:
            _idem_release(idem_key)
        return _error(422, exc.code, exc.message, request_id)

    source_key = promoted.validated_key

    try:
        with get_session() as session:
            ws = ensure_workspace(session, workspace)
            document = Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=file.filename or "upload",
                mime_type=promoted.mime_type,
                file_size_bytes=promoted.size_bytes,
                sha256=promoted.sha256,
                status="processing",
            )
            session.add(document)
            version = DocumentVersion(
                id=dv_id,
                document_id=doc_id,
                version_number=1,
                source_object_key=source_key,
                sha256=promoted.sha256,
                page_count=promoted.page_count,
            )
            session.add(version)
            run = ProcessingRun(
                id=run_id,
                document_version_id=dv_id,
                workspace_id=ws.id,
                pipeline_profile=settings.default_pipeline_profile,
                engine_name="pipeline",
                engine_version="0.1.0",
                status="queued",
                total_pages=promoted.page_count,
            )
            session.add(run)
    except Exception:
        # Compensation: promote already moved the object to validated/; if the
        # DB insert/commit fails, delete the promoted object so it is not
        # orphaned with no Document row (best-effort, swallow secondary errors).
        try:
            store.delete(promoted.validated_key)
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
        if idem_key:
            _idem_release(idem_key)
        raise

    result = {
        "processing_run_id": run_id,
        "document_id": doc_id,
        "status": "queued",
        "status_url": f"/api/v1/runs/{run_id}",
    }
    if idem_key:
        _idem_put(idem_key, result)
    return result


# ---------------------------------------------------------------------------
# §13.2 two-step upload: create session -> PUT bytes -> complete-upload.
#
# The one-shot POST /documents above remains for simple clients. This path
# separates "reserve a quarantine key" from "send the bytes" from "validate and
# enqueue", which is what a real presigned-POST flow needs (the bytes never
# pass through the API process in production). Sessions live in the DB
# (upload_sessions table) so any API replica can serve PUT/complete for a
# session created on another process.
# ---------------------------------------------------------------------------

_UPLOAD_SESSION_TTL_SECONDS = 900.0


def _as_utc(dt: datetime) -> datetime:
    """SQLite returns naive datetimes even for DateTime(timezone=True)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _load_upload_session(upload_id: str, workspace: str) -> UploadSession | None:
    """Fetch a session by id, scoped to ``workspace``; prune if expired."""
    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        if row is None or row.workspace_id != workspace:
            return None
        if _as_utc(row.expires_at) <= datetime.now(timezone.utc):
            session.delete(row)
            return None
        session.expunge(row)  # detached copy; caller only reads scalars
        return row


def _delete_upload_session(upload_id: str) -> None:
    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        if row is not None:
            session.delete(row)


@app.post("/api/v1/documents/upload-session", status_code=201)
async def create_upload_session(
    request: Request,
    principal: Principal = Depends(_require_documents_write),
):
    workspace = principal.workspace
    body = await request.json()
    filename = str(body.get("filename") or "upload")
    content_type = body.get("content_type")
    settings = get_settings()

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err

    upload_id = f"upl_{uuid.uuid4().hex[:16]}"
    from opendoc_ai.storage.quarantine import generate_internal_key

    quarantine_key = generate_internal_key(workspace, upload_id, filename)
    expires_at = time.time() + _UPLOAD_SESSION_TTL_SECONDS
    with get_session() as session:
        session.add(
            UploadSession(
                id=upload_id,
                workspace_id=workspace,
                filename=filename,
                content_type=content_type,
                quarantine_key=quarantine_key,
                size_bytes=None,
                sha256=None,
                expires_at=datetime.fromtimestamp(expires_at, timezone.utc),
            )
        )
    response = {
        "upload_id": upload_id,
        "upload_url": f"/api/v1/uploads/{upload_id}",
        "quarantine_key": quarantine_key,
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(),
        "max_bytes": settings.max_upload_bytes,
    }
    # Presigned upload (opt-in): include storage/presign.presign_upload() output
    # when OPENDOC_PRESIGN_ENABLED is true. Local stores return an API-relative
    # URL (kept as upload_url above for the session flow); S3 returns a real
    # signed PUT which we surface under upload_url + method/headers.
    if settings.presign_enabled and presign_upload is not None:
        try:
            presigned = presign_upload(
                _store(),
                key=quarantine_key,
                content_type=content_type or "application/octet-stream",
                max_bytes=settings.max_upload_bytes,
                expires_in=settings.presign_expiry_seconds,
            )
            response["method"] = presigned.get("method", "PUT")
            response["headers"] = presigned.get("headers", {})
            # Real absolute URLs (S3) replace the session URL; local
            # API-relative paths stay on the session PUT route.
            signed_url = str(presigned.get("upload_url") or "")
            if signed_url.startswith(("http://", "https://")):
                response["upload_url"] = signed_url
            response["presigned"] = presigned
        except PresignError as exc:
            return _error(422, exc.code, exc.message, _request_id(request))
        except Exception:
            pass  # presign is best-effort; session creation still succeeds
    return response


@app.put("/api/v1/uploads/{upload_id}", status_code=200)
async def put_upload_bytes(
    upload_id: str,
    request: Request,
    principal: Principal = Depends(_require_documents_write),
):
    workspace = principal.workspace
    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err

    session_row = _load_upload_session(upload_id, workspace)
    if session_row is None:
        raise HTTPException(status_code=404, detail="upload_session_not_found")

    settings = get_settings()
    if _content_length_too_large(request, settings.max_upload_bytes):
        return _error(413, "FILE_TOO_LARGE", "File exceeds the upload limit.", _request_id(request))

    # Streaming read with a running counter: bounded even for chunked bodies
    # (no usable Content-Length); aborts as soon as the limit is crossed.
    data = await _read_body_capped(request, settings.max_upload_bytes)
    if data is None:
        return _error(413, "FILE_TOO_LARGE", "File exceeds the upload limit.", _request_id(request))

    import hashlib

    _store().put(
        session_row.quarantine_key,
        data,
        content_type=session_row.content_type or "application/octet-stream",
    )
    sha256 = hashlib.sha256(data).hexdigest()
    with get_session() as session:
        row = session.get(UploadSession, upload_id)
        if row is not None:
            row.size_bytes = len(data)
            row.sha256 = sha256
    return {
        "upload_id": upload_id,
        "size_bytes": len(data),
        "sha256": sha256,
        "status": "uploaded",
    }


@app.post("/api/v1/uploads/{upload_id}/complete", status_code=202)
def complete_upload(
    upload_id: str,
    request: Request,
    principal: Principal = Depends(_require_documents_write),
):
    workspace = principal.workspace
    settings = get_settings()
    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err
    session_row = _load_upload_session(upload_id, workspace)
    if session_row is None:
        raise HTTPException(status_code=404, detail="upload_session_not_found")
    # size_bytes is set by put_upload_bytes (API-relative flow). In the
    # presigned flow the client PUTs directly to storage, so it stays None —
    # accept that path when the object is already present; still 409 otherwise.
    # A 409 must NOT consume the session (retryable after a real PUT).
    if session_row.size_bytes is None and not _store().exists(
        session_row.quarantine_key
    ):
        raise HTTPException(status_code=409, detail="upload_bytes_missing")

    # Atomic claim: DELETE the session row so only one concurrent complete
    # wins. The loser sees rowcount == 0 and 404s — no double promote, no
    # double Document row. Claim happens after the 409 gate (which must keep
    # the session) and before promote/quota so the critical section is
    # single-winner end to end.
    with get_session() as session:
        claimed = session.execute(
            delete(UploadSession).where(
                UploadSession.id == upload_id,
                UploadSession.workspace_id == workspace,
            )
        ).rowcount
    if claimed != 1:
        raise HTTPException(status_code=404, detail="upload_session_not_found")

    # Check quota BEFORE promote so a 507 cannot orphan an object in validated/.
    # Size is already known from put_upload_bytes (session_row.size_bytes).
    # When size_bytes is None (presigned direct-to-S3) skip the pre-check and
    # fall back to promoted.size_bytes after promote (with compensation below).
    incoming_bytes = (
        int(session_row.size_bytes) if session_row.size_bytes is not None else None
    )
    if incoming_bytes is not None:
        with get_session() as session:
            quota_err = _enforce_upload_quota(
                session, workspace, incoming_bytes, _request_id(request)
            )
            if quota_err is not None:
                return quota_err

    from opendoc_ai.storage.quarantine import QuarantineError, promote_from_quarantine

    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    dv_id = f"dv_{uuid.uuid4().hex[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:16]}"

    try:
        promoted = promote_from_quarantine(
            _store(),
            session_row.quarantine_key,
            workspace_id=workspace,
            document_id=doc_id,
            document_version_id=dv_id,
            filename=session_row.filename,
            declared_mime=session_row.content_type,
            max_bytes=settings.max_upload_bytes,
            max_pages=settings.max_pages,
        )
    except ValidationError as exc:
        status = {
            "FILE_TOO_LARGE": 413,
            "UNSUPPORTED_FORMAT": 415,
            "PASSWORD_PROTECTED": 422,
            "PAGE_LIMIT_EXCEEDED": 422,
            "DECOMPRESSION_BOMB": 413,
        }.get(exc.code, 422)
        return _error(status, exc.code, exc.message, _request_id(request))
    except QuarantineError as exc:
        return _error(422, exc.code, exc.message, _request_id(request))

    try:
        with get_session() as session:
            # Fallback for presigned flow (size_bytes None): use promoted.size_bytes
            # (actual bytes at promote time). On quota failure here the object is
            # already promoted — delete it before returning the 507.
            if incoming_bytes is None:
                quota_err = _enforce_upload_quota(
                    session, workspace, int(promoted.size_bytes), _request_id(request)
                )
                if quota_err is not None:
                    try:
                        _store().delete(promoted.validated_key)
                    except Exception:  # noqa: BLE001 - best effort cleanup
                        pass
                    return quota_err
            ws = ensure_workspace(session, workspace)
            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name=session_row.filename,
                    mime_type=promoted.mime_type,
                    file_size_bytes=promoted.size_bytes,
                    sha256=promoted.sha256,
                    status="processing",
                )
            )
            session.add(
                DocumentVersion(
                    id=dv_id,
                    document_id=doc_id,
                    version_number=1,
                    source_object_key=promoted.validated_key,
                    sha256=promoted.sha256,
                    page_count=promoted.page_count,
                )
            )
            session.add(
                ProcessingRun(
                    id=run_id,
                    document_version_id=dv_id,
                    workspace_id=ws.id,
                    pipeline_profile=settings.default_pipeline_profile,
                    engine_name="pipeline",
                    engine_version="0.1.0",
                    status="queued",
                    total_pages=promoted.page_count,
                )
            )
            # Session row was already claimed (DELETEd) at the start of
            # complete_upload; a second concurrent complete 404s on claim.
    except Exception:
        # Compensation: promote already moved the object to validated/; if the
        # DB insert/commit fails, delete the promoted object so it is not
        # orphaned with no Document row (best-effort, swallow secondary errors).
        try:
            _store().delete(promoted.validated_key)
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
        raise

    return {
        "processing_run_id": run_id,
        "document_id": doc_id,
        "status": "queued",
        "status_url": f"/api/v1/runs/{run_id}",
    }


@app.get("/api/v1/documents")
def get_documents(
    principal: Principal = Depends(_require_documents_read),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        docs = list_documents(session, ws.id, limit=limit, offset=offset)
        total = session.scalar(
            select(func.count()).select_from(Document).where(
                Document.workspace_id == ws.id, Document.deleted_at.is_(None)
            )
        ) or 0
        return {
            "items": [
                {
                    "document_id": d.id,
                    "display_name": d.display_name,
                    "status": d.status,
                    "created_at": d.created_at.isoformat(),
                }
                for d in docs
            ],
            "limit": limit,
            "offset": offset,
            "total": total,
            "has_more": (offset + limit) < total,
        }


@app.get("/api/v1/documents/{document_id}")
def get_document_detail(
    document_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        doc = get_document(session, document_id, ws.id)
        if doc is None:
            raise HTTPException(status_code=404, detail="document_not_found")
        runs = list_runs(session, doc.id, ws.id)
        return {
            "document_id": doc.id,
            "display_name": doc.display_name,
            "mime_type": doc.mime_type,
            "sha256": doc.sha256,
            "status": doc.status,
            "runs": [{"processing_run_id": r.id, "status": r.status} for r in runs],
        }


@app.delete("/api/v1/documents/{document_id}", status_code=200)
def delete_document(
    document_id: str,
    principal: Principal = Depends(_require_documents_write),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        doc = get_document(session, document_id, ws.id)
        if doc is None:
            raise HTTPException(status_code=404, detail="document_not_found")
        # Soft delete only: storage objects (original PDF, run artifacts) are
        # intentionally retained. Physical deletion is deferred to a follow-up
        # retention/GC job (candidates: quarantine.py / idempotency_store.py
        # already call store.delete; a periodic job can sweep
        # Document.deleted_at < now - N days).
        doc.deleted_at = datetime.now(timezone.utc)
        doc.status = "deleted"
        session.flush()
        return {
            "document_id": doc.id,
            "status": "deleted",
            "deleted_at": doc.deleted_at.isoformat(),
        }


@app.get("/api/v1/documents/{document_id}/runs")
def list_document_runs(
    document_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        doc = get_document(session, document_id, ws.id)
        if doc is None:
            raise HTTPException(status_code=404, detail="document_not_found")
        runs = list_runs(session, doc.id, ws.id)
        return {
            "document_id": doc.id,
            "items": [
                {
                    "processing_run_id": r.id,
                    "status": r.status,
                    "stage": r.stage,
                    "created_at": r.created_at.isoformat(),
                }
                for r in runs
            ],
        }


@app.get("/api/v1/runs/{run_id}/pages/{page_number}")
def run_page(
    run_id: str,
    page_number: int,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if is_run_document_deleted(session, run):
            raise HTTPException(status_code=410, detail="document_deleted")
        if run.status not in ("succeeded", "review_required"):
            raise HTTPException(status_code=409, detail=f"result_not_ready:{run.status}")
        arts = {a.artifact_type: a.object_key for a in artifacts_for_run(session, run_id)}
        canonical_key = arts.get("canonical_document")
        if not canonical_key:
            raise HTTPException(status_code=409, detail="result_not_ready")
    raw = _store().get(canonical_key)
    doc = json.loads(raw)
    pages = doc.get("pages", [])
    for p in pages:
        if p.get("page_number") == page_number:
            return {"page": p}
    raise HTTPException(status_code=404, detail="page_not_found")


@app.get("/api/v1/runs/{run_id}/pages/{page_number}/image")
def run_page_image(
    run_id: str,
    page_number: int,
    principal: Principal = Depends(_require_documents_read),
):
    """Serve the rendered PNG for a page (artifact ``page_image_pNNNN``).

    Workspace-scoped: the run must belong to the principal's workspace.
    Returns 404 when the page image artifact is missing (never rendered,
    or wrong page).
    """
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if is_run_document_deleted(session, run):
            raise HTTPException(status_code=410, detail="document_deleted")
        arts = {a.artifact_type: a.object_key for a in artifacts_for_run(session, run_id)}
        artifact_type = f"page_image_p{page_number:04d}"
        # Prefer the registry row when present; fall back to the worker's
        # conventional object key (page_image_pNNNN rows may be absent from
        # the artifacts table depending on schema constraints).
        key = arts.get(artifact_type) or f"runs/{run_id}/{artifact_type}"
    store = _store()
    if not store.exists(key):
        raise HTTPException(status_code=404, detail="page_image_not_found")
    return Response(content=store.get(key), media_type="image/png")


@app.post("/api/v1/documents/{document_id}/process", status_code=202)
async def reprocess(
    document_id: str,
    request: Request,
    principal: Principal = Depends(_require_documents_write),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    pipeline_profile: str | None = None,
):
    workspace = principal.workspace
    idem_key = _idem_scope(workspace, request, idempotency_key) if idempotency_key else ""
    if idem_key:
        status, payload = _idem_begin(idem_key)
        if status == "hit":
            return JSONResponse(status_code=202, content=payload)
        if status == "busy":
            return _error(
                409,
                "idempotency_in_progress",
                "a request with this Idempotency-Key is already running",
                _request_id(request),
            )

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        if idem_key:
            _idem_release(idem_key)
        return rate_err

    # FR-008: optional JSON body with per-run pipeline overrides.
    from opendoc_ai.api.run_options import parse_run_options

    body: dict | None = None
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("application/json"):
        try:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = None
    options = parse_run_options(body)

    settings = get_settings()
    profile = (
        options.get("pipeline_profile")
        or pipeline_profile
        or settings.default_pipeline_profile
    )
    # Persist the full override set (including the effective profile) so the
    # worker can replay the exact configuration for this run.
    config = dict(options)
    config["pipeline_profile"] = profile
    try:
        with get_session() as session:
            ws = ensure_workspace(session, workspace)
            doc = get_document(session, document_id, ws.id)
            if doc is None:
                raise HTTPException(status_code=404, detail="document_not_found")
            version = latest_version(session, doc.id)
            if version is None:
                raise HTTPException(status_code=422, detail="no_version")
            run = ProcessingRun(
                id=f"run_{uuid.uuid4().hex[:16]}",
                document_version_id=version.id,
                workspace_id=ws.id,
                pipeline_profile=profile,
                engine_name="pipeline",
                engine_version="0.1.0",
                config_json=json.dumps(config, ensure_ascii=False),
                status="queued",
                total_pages=version.page_count,
            )
            session.add(run)
            session.flush()
            run_id = run.id
    except BaseException:
        # HTTPException 404/422 and any DB failure must clear the marker so
        # the key is not stuck busy until the TTL lease expires.
        if idem_key:
            _idem_release(idem_key)
        raise
    result = {"processing_run_id": run_id, "status": "queued", "status_url": f"/api/v1/runs/{run_id}"}
    if idem_key:
        _idem_put(idem_key, result)
    return result


@app.get("/api/v1/runs/{run_id}")
def run_status(
    run_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        return {
            "processing_run_id": run.id,
            "status": run.status,
            "stage": run.stage,
            "progress": {
                "completed_pages": run.completed_pages,
                "total_pages": run.total_pages,
            },
            "attempt": run.attempt,
            "error_code": run.error_code,
            "error_message": run.error_message_safe,
            "updated_at": (run.completed_at or run.started_at or run.created_at).isoformat(),
        }


@app.get("/api/v1/runs/{run_id}/result")
def run_result(
    run_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if is_run_document_deleted(session, run):
            raise HTTPException(status_code=410, detail="document_deleted")
        if not run.result_key:
            raise HTTPException(status_code=409, detail=f"result_not_ready:{run.status}")
        key = run.result_key
    raw = _store().get(key)
    return Response(content=raw, media_type="application/json")


@app.get("/api/v1/runs/{run_id}/export")
def run_export(
    run_id: str,
    format: str = Query(default="md", pattern="^(md|markdown|json|txt)$"),
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if is_run_document_deleted(session, run):
            raise HTTPException(status_code=410, detail="document_deleted")
        arts = {a.artifact_type: a.object_key for a in artifacts_for_run(session, run_id)}
        if "markdown" not in arts and format in ("md", "markdown"):
            raise HTTPException(status_code=409, detail="export_not_ready")
        if "canonical_document" not in arts and format in ("json", "txt"):
            raise HTTPException(status_code=409, detail="export_not_ready")
    store = _store()
    if format in ("md", "markdown"):
        return Response(content=store.get(arts["markdown"]), media_type="text/markdown")
    if format == "json":
        return Response(content=store.get(arts["canonical_document"]), media_type="application/json")
    from opendoc_ai.export.json_export import from_json
    from opendoc_ai.export.text import canonical_to_text

    doc = from_json(store.get(arts["canonical_document"]))
    return Response(content=canonical_to_text(doc), media_type="text/plain")


@app.get("/api/v1/runs/{run_id}/artifacts")
def run_artifacts(
    run_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if is_run_document_deleted(session, run):
            raise HTTPException(status_code=410, detail="document_deleted")
        return {
            "items": [
                {
                    "artifact_type": a.artifact_type,
                    "object_key": a.object_key,
                    "mime_type": a.mime_type,
                    "size_bytes": a.size_bytes,
                }
                for a in artifacts_for_run(session, run_id)
            ]
        }


@app.post("/api/v1/runs/{run_id}/review")
async def save_review(
    run_id: str,
    request: Request,
    principal: Principal = Depends(_require_review_write),
):
    workspace = principal.workspace
    body = await request.json()
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        event = add_review_event(
            session,
            run_id=run_id,
            element_id=body.get("element_id"),
            before=body.get("before", {}),
            after=body.get("after", {}),
        )
        session.flush()
        event_id = event.id
    return {"review_event_id": event_id}


# ---------------------------------------------------------------------------
# Document classification (Phase 3.4) — offline rules path only.
#
# Loads the run's canonical artifact, classifies it with the keyword/layout
# rules (no network, no LLM), persists a document_classifications row, and
# returns it. The optional LLM path is never invoked here: it requires
# OPENDOC_LLM_PROVIDER and is feature-flagged off by default.
# ---------------------------------------------------------------------------


def _canonical_text_and_elements(raw: bytes | str) -> tuple[str, list]:
    """Flatten a canonical-document payload into ``(text, elements)``.

    Elements keep their original shape (dict or pydantic object) so
    ``classify_document`` can read both layout types and text. Unparseable
    payloads yield empty results — never raises, never logs content.
    """
    try:
        from opendoc_ai.export.json_export import from_json

        doc = from_json(raw)
    except Exception:
        try:
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except Exception:
            return "", []
        if not isinstance(data, dict):
            return "", []
        texts: list[str] = []
        elements: list = []
        for page in data.get("pages") or []:
            for el in page.get("elements") or []:
                if isinstance(el, dict):
                    elements.append(el)
                    text = str(el.get("text") or "")
                    if text:
                        texts.append(text)
        return "\n".join(texts), elements

    texts = []
    elements = []
    for page in getattr(doc, "pages", []) or []:
        for el in getattr(page, "elements", []) or []:
            elements.append(el)
            text = str(getattr(el, "text", "") or "")
            if text:
                texts.append(text)
    return "\n".join(texts), elements


@app.post("/api/v1/runs/{run_id}/classify")
def classify_run(
    run_id: str,
    principal: Principal = Depends(_require_documents_write),
):
    """Classify the run's canonical document and persist the result.

    Workspace-scoped: the run must belong to the principal's workspace.
    404 when the run is missing; 409 ``result_not_ready`` when no canonical
    artifact exists yet (processing still queued/running).
    """
    from opendoc_ai.classify.document_class import classify_document, persist_classification

    workspace = principal.workspace
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        version = session.get(DocumentVersion, run.document_version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="document_not_found")
        document_id = version.document_id

        key = run.result_key
        if not key:
            arts = {a.artifact_type: a.object_key for a in artifacts_for_run(session, run_id)}
            key = arts.get("canonical_document")
        if not key:
            raise HTTPException(status_code=409, detail=f"result_not_ready:{run.status}")

        store = _store()
        try:
            if not store.exists(key):
                raise FileNotFoundError(key)
            raw = store.get(key)
        except Exception:
            # Missing/unreadable object: same contract as run_result (409).
            raise HTTPException(status_code=409, detail=f"result_not_ready:{run.status}")

        text, elements = _canonical_text_and_elements(raw)
        result = classify_document(text, elements)
        classification_id = persist_classification(
            session, document_id, run_id, ws.id, result
        )
        created_at = None
        if classification_id:
            session.flush()
            row = session.get(DocumentClassification, classification_id)
            if row is not None and row.created_at is not None:
                created_at = row.created_at.isoformat()

    return {
        "classification_id": classification_id,
        "document_id": document_id,
        "run_id": run_id,
        "doc_type": result.doc_type,
        "confidence": result.confidence,
        "method": result.method,
        "evidence": list(result.evidence),
        "created_at": created_at,
    }


# ---------------------------------------------------------------------------
# Mount the Phase 3 feature routers (WIRE-2). Each router defines its full
# /api/v1 path, so no prefix is passed here. Registered after the routes
# above; CORS/authz/audit middlewares are installed earlier and untouched.
# ---------------------------------------------------------------------------

if _QA_ROUTER is not None:
    app.include_router(_QA_ROUTER)

if _RAG_ROUTER is not None:
    app.include_router(_RAG_ROUTER)

if _FEEDBACK_ROUTER is not None:
    app.include_router(_FEEDBACK_ROUTER)
