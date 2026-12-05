"""FastAPI control plane (Master Plan §13).

Endpoints are workspace-scoped via the ``X-Workspace`` header (default: default).
Auth is enforced when ``OPENDOC_API_KEY`` is set; otherwise the API is open.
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
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import (
    add_review_event,
    artifacts_for_run,
    ensure_workspace,
    get_document,
    get_run,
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
    from opendoc_ai.observability.tracing import start_span
except Exception:  # pragma: no cover - tracing module always imports
    from contextlib import contextmanager

    @contextmanager
    def start_span(name: str, **attributes):  # type: ignore[no-redef]
        yield None

_IDEMPOTENCY_CACHE: dict[str, dict] = {}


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


def _idem_get(key: str) -> dict | None:
    """Look up an Idempotency-Key: durable store first, then in-process cache."""
    if not key:
        return None
    store = _idempotency_store()
    if store is not None:
        try:
            cached = store.get(key)
            if cached is not None:
                # Warm the process-local cache so subsequent hits are cheap.
                _IDEMPOTENCY_CACHE[key] = cached
                return cached
        except Exception:
            pass
    return _IDEMPOTENCY_CACHE.get(key)


def _idem_put(key: str, payload: dict) -> None:
    """Persist an idempotent response (in-process always; durable when possible)."""
    if not key:
        return
    _IDEMPOTENCY_CACHE[key] = payload
    store = _idempotency_store()
    if store is not None:
        try:
            store.put(key, payload)
        except Exception:
            pass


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


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    rid = _request_id(request)
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    code_map = {
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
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
    workspace: str = Header(default="default", alias="X-Workspace"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    settings = get_settings()
    data = await file.read()
    request_id = _request_id(request)

    if idempotency_key:
        cached = _idem_get(idempotency_key)
        if cached is not None:
            return JSONResponse(status_code=202, content=cached)

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err

    store = _store()
    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    dv_id = f"dv_{uuid.uuid4().hex[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:16]}"
    upload_id = f"upl_{uuid.uuid4().hex[:12]}"

    # §13.2 quarantine flow: write to quarantine/ first, then validate and promote.
    from opendoc_ai.storage.quarantine import generate_internal_key, promote_from_quarantine, QuarantineError

    quarantine_key = generate_internal_key(workspace, upload_id, file.filename or "upload")
    store.put(quarantine_key, data, content_type=file.content_type or "application/octet-stream")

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
        return _error(422, exc.code, exc.message, request_id)

    source_key = promoted.validated_key

    with get_session() as session:
        quota_err = _enforce_upload_quota(session, workspace, promoted.size_bytes, request_id)
        if quota_err is not None:
            return quota_err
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

    result = {
        "processing_run_id": run_id,
        "document_id": doc_id,
        "status": "queued",
        "status_url": f"/api/v1/runs/{run_id}",
    }
    if idempotency_key:
        _idem_put(idempotency_key, result)
    return result


# ---------------------------------------------------------------------------
# §13.2 two-step upload: create session -> PUT bytes -> complete-upload.
#
# The one-shot POST /documents above remains for simple clients. This path
# separates "reserve a quarantine key" from "send the bytes" from "validate and
# enqueue", which is what a real presigned-POST flow needs (the bytes never
# pass through the API process in production). Sessions are kept in-process
# for the MVP; a production deployment would store them in the DB.
# ---------------------------------------------------------------------------

_UPLOAD_SESSIONS: dict[str, dict] = {}
_UPLOAD_SESSION_TTL_SECONDS = 900.0


def _prune_upload_sessions() -> None:
    now = time.time()
    for key in [k for k, v in _UPLOAD_SESSIONS.items() if v["expires_at"] <= now]:
        _UPLOAD_SESSIONS.pop(key, None)


@app.post("/api/v1/documents/upload-session", status_code=201)
async def create_upload_session(
    request: Request,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    body = await request.json()
    filename = str(body.get("filename") or "upload")
    content_type = body.get("content_type")
    settings = get_settings()

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err

    _prune_upload_sessions()
    upload_id = f"upl_{uuid.uuid4().hex[:16]}"
    from opendoc_ai.storage.quarantine import generate_internal_key

    quarantine_key = generate_internal_key(workspace, upload_id, filename)
    expires_at = time.time() + _UPLOAD_SESSION_TTL_SECONDS
    _UPLOAD_SESSIONS[upload_id] = {
        "workspace": workspace,
        "filename": filename,
        "content_type": content_type,
        "quarantine_key": quarantine_key,
        "expires_at": expires_at,
        "size_bytes": None,
        "sha256": None,
    }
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err

    _prune_upload_sessions()
    session_info = _UPLOAD_SESSIONS.get(upload_id)
    if session_info is None or session_info["workspace"] != workspace:
        raise HTTPException(status_code=404, detail="upload_session_not_found")

    settings = get_settings()
    data = await request.body()
    if len(data) > settings.max_upload_bytes:
        return _error(413, "FILE_TOO_LARGE", "File exceeds the upload limit.", _request_id(request))

    import hashlib

    _store().put(
        session_info["quarantine_key"],
        data,
        content_type=session_info["content_type"] or "application/octet-stream",
    )
    session_info["size_bytes"] = len(data)
    session_info["sha256"] = hashlib.sha256(data).hexdigest()
    return {
        "upload_id": upload_id,
        "size_bytes": len(data),
        "sha256": session_info["sha256"],
        "status": "uploaded",
    }


@app.post("/api/v1/uploads/{upload_id}/complete", status_code=202)
def complete_upload(
    upload_id: str,
    request: Request,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    settings = get_settings()
    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
        return rate_err
    _prune_upload_sessions()
    session_info = _UPLOAD_SESSIONS.get(upload_id)
    if session_info is None or session_info["workspace"] != workspace:
        raise HTTPException(status_code=404, detail="upload_session_not_found")
    if session_info["size_bytes"] is None:
        raise HTTPException(status_code=409, detail="upload_bytes_missing")

    from opendoc_ai.storage.quarantine import QuarantineError, promote_from_quarantine

    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    dv_id = f"dv_{uuid.uuid4().hex[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:16]}"

    try:
        promoted = promote_from_quarantine(
            _store(),
            session_info["quarantine_key"],
            workspace_id=workspace,
            document_id=doc_id,
            document_version_id=dv_id,
            filename=session_info["filename"],
            declared_mime=session_info["content_type"],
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

    with get_session() as session:
        quota_err = _enforce_upload_quota(
            session, workspace, int(session_info["size_bytes"] or 0), _request_id(request)
        )
        if quota_err is not None:
            return quota_err
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=session_info["filename"],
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

    _UPLOAD_SESSIONS.pop(upload_id, None)
    return {
        "processing_run_id": run_id,
        "document_id": doc_id,
        "status": "queued",
        "status_url": f"/api/v1/runs/{run_id}",
    }


@app.get("/api/v1/documents")
def get_documents(
    workspace: str = Header(default="default", alias="X-Workspace"),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
):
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        doc = get_document(session, document_id, ws.id)
        if doc is None:
            raise HTTPException(status_code=404, detail="document_not_found")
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    """Serve the rendered PNG for a page (artifact ``page_image_pNNNN``).

    Workspace-scoped: the run must belong to ``X-Workspace``. Returns 404 when
    the page image artifact is missing (never rendered, or wrong page).
    """
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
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
    workspace: str = Header(default="default", alias="X-Workspace"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    pipeline_profile: str | None = None,
):
    if idempotency_key:
        cached = _idem_get(idempotency_key)
        if cached is not None:
            return JSONResponse(status_code=202, content=cached)

    rate_err = _check_workspace_rate(workspace, _request_id(request))
    if rate_err is not None:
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
    result = {"processing_run_id": run_id, "status": "queued", "status_url": f"/api/v1/runs/{run_id}"}
    if idempotency_key:
        _idem_put(idempotency_key, result)
    return result


@app.get("/api/v1/runs/{run_id}")
def run_status(
    run_id: str,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        if not run.result_key:
            raise HTTPException(status_code=409, detail=f"result_not_ready:{run.status}")
        key = run.result_key
    raw = _store().get(key)
    return Response(content=raw, media_type="application/json")


@app.get("/api/v1/runs/{run_id}/export")
def run_export(
    run_id: str,
    format: str = Query(default="md", pattern="^(md|markdown|json|txt)$"),
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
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
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        return {
            "items": [
                {"artifact_type": a.artifact_type, "mime_type": a.mime_type, "size_bytes": a.size_bytes}
                for a in artifacts_for_run(session, run_id)
            ]
        }


@app.post("/api/v1/runs/{run_id}/review")
async def save_review(
    run_id: str,
    request: Request,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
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
