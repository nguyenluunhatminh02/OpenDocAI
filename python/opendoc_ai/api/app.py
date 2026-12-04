"""FastAPI control plane (Master Plan §13).

Endpoints are workspace-scoped via the ``X-Workspace`` header (default: default).
Auth is intentionally minimal for local/self-host MVP; API key support is a
production-hardening step.
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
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
    from opendoc_ai.api.sse import router as sse_router
    _SSE_ROUTER = sse_router
except Exception:
    _SSE_ROUTER = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with get_session() as session:
        ensure_workspace(session)
    yield


app = FastAPI(title="OpenDoc AI", version="0.1.0", lifespan=lifespan)
if _SSE_ROUTER is not None:
    app.include_router(_SSE_ROUTER)


def _store() -> LocalObjectStore:
    return LocalObjectStore(get_settings().data_dir / "objects")


def _workspace(header: str | None) -> str:
    return header or "default"


def _error(status: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request_id, "details": {}},
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.post("/api/v1/documents", status_code=202)
async def upload_document(
    request: Request,
    file: UploadFile,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    settings = get_settings()
    data = await file.read()
    request_id = request.headers.get("x-request-id", f"req_{uuid.uuid4().hex[:12]}")
    try:
        info = validate_upload(
            file.filename or "upload",
            data,
            declared_mime=file.content_type,
            max_bytes=settings.max_upload_bytes,
            max_pages=settings.max_pages,
            allowed_mime_types=settings.allowed_mime_types,
        )
    except ValidationError as exc:
        status = {
            "FILE_TOO_LARGE": 413,
            "UNSUPPORTED_FORMAT": 415,
            "INVALID_FILE": 422,
            "PASSWORD_PROTECTED": 422,
            "PAGE_LIMIT_EXCEEDED": 422,
        }.get(exc.code, 422)
        return _error(status, exc.code, exc.message, request_id)

    store = _store()
    doc_id = f"doc_{uuid.uuid4().hex[:16]}"
    dv_id = f"dv_{uuid.uuid4().hex[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:16]}"
    source_key = f"validated/{workspace}/{doc_id}/{dv_id}/source{info.extension}"

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        document = Document(
            id=doc_id,
            workspace_id=ws.id,
            display_name=file.filename or "upload",
            mime_type=info.mime_type,
            file_size_bytes=info.size_bytes,
            sha256=info.sha256,
            status="processing",
        )
        session.add(document)
        version = DocumentVersion(
            id=dv_id,
            document_id=doc_id,
            version_number=1,
            source_object_key=source_key,
            sha256=info.sha256,
            page_count=info.page_count,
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
            total_pages=info.page_count,
        )
        session.add(run)

    store.put(source_key, data, content_type=info.mime_type)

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
    from datetime import datetime, timezone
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


@app.post("/api/v1/documents/{document_id}/process", status_code=202)
def reprocess(
    document_id: str,
    workspace: str = Header(default="default", alias="X-Workspace"),
):
    settings = get_settings()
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
            pipeline_profile=settings.default_pipeline_profile,
            engine_name="pipeline",
            engine_version="0.1.0",
            status="queued",
            total_pages=version.page_count,
        )
        session.add(run)
        session.flush()
        run_id = run.id
    return {"processing_run_id": run_id, "status": "queued", "status_url": f"/api/v1/runs/{run_id}"}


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
    store = _store()
    if format in ("md", "markdown"):
        return Response(content=store.get(arts["markdown"]), media_type="text/markdown")
    if format == "json":
        return Response(content=store.get(arts["canonical_document"]), media_type="application/json")
    from opendoc_ai.export.json_export import from_json
    from opendoc_ai.export.markdown import to_markdown

    doc = from_json(store.get(arts["canonical_document"]))
    return Response(content=to_markdown(doc), media_type="text/plain")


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
                {"artifact_type": a.artifact_type, "object_key": a.object_key, "mime_type": a.mime_type}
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
