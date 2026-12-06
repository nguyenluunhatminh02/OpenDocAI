"""Server-Sent Events (SSE) endpoint for live processing-run status.

Exposes ``GET /api/v1/runs/{run_id}/events`` as a ``text/event-stream`` that
polls the database for the run's status roughly every 0.3 seconds and emits an
``event: status`` message whenever the status/stage/progress changes. The
stream stops at a terminal status (``succeeded``, ``failed``, ``cancelled`` or
``review_required``), when the client disconnects, or after a caller-supplied
maximum duration (``max_seconds``).

Runs are workspace-scoped via the authenticated principal (see
``opendoc_ai.api.authz``), mirroring the rest of the control plane (see
``opendoc_ai.api.app``). This router is intentionally
independent of ``app.py`` so it can be included by the application factory
without touching that file:

    from opendoc_ai.api.sse import router as sse_router
    app.include_router(sse_router)
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from opendoc_ai.api.authz import Principal, require_authorization
from opendoc_ai.db import get_session
from opendoc_ai.db.models import ProcessingRun
from opendoc_ai.db.repository import ensure_workspace, get_run

router = APIRouter()


def _require_documents_read(request: Request) -> Principal:
    """Authorize a run-events stream read against the caller's principal."""
    return require_authorization(request, "documents:read")


# Statuses that mean the run will not progress any further.
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "review_required"}
)

DEFAULT_POLL_INTERVAL_SECONDS: float = 0.3
DEFAULT_MAX_SECONDS: float = 300.0


def _sse(event: str, data: dict[str, Any]) -> str:
    """Format one SSE frame (event name + JSON payload + blank line)."""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def _run_snapshot(run: ProcessingRun) -> dict[str, Any]:
    """Build the JSON payload for a run, matching ``/api/v1/runs/{id}`` shape."""
    updated = run.completed_at or run.started_at or run.created_at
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
        "updated_at": updated.isoformat() if updated is not None else None,
    }


def _load_snapshot(run_id: str, workspace: str) -> dict[str, Any] | None:
    """Read the current run snapshot, scoped to ``workspace``.

    Returns ``None`` when the run does not exist in that workspace. A fresh
    session per poll keeps the stream independent of any request-scoped session
    and guarantees the worker's committed updates are observed.
    """
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            return None
        return _run_snapshot(run)


async def _event_stream(
    run_id: str,
    workspace: str,
    poll_interval: float,
    max_seconds: float,
) -> AsyncIterator[str]:
    """Yield SSE frames until the run is terminal, times out, or vanishes."""
    deadline = time.monotonic() + max_seconds
    last_signature: tuple[Any, ...] | None = None

    while True:
        snapshot = _load_snapshot(run_id, workspace)
        if snapshot is None:
            # The run was deleted (or moved) mid-stream.
            yield _sse("error", {"code": "run_not_found", "processing_run_id": run_id})
            return

        signature = (
            snapshot["status"],
            snapshot["stage"],
            snapshot["progress"]["completed_pages"],
            snapshot["progress"]["total_pages"],
            snapshot["attempt"],
        )
        if signature != last_signature:
            yield _sse("status", snapshot)
            last_signature = signature

        if snapshot["status"] in TERMINAL_STATUSES:
            yield _sse("end", {"processing_run_id": run_id, "status": snapshot["status"]})
            return

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            yield _sse(
                "timeout",
                {
                    "processing_run_id": run_id,
                    "status": snapshot["status"],
                    "max_seconds": max_seconds,
                },
            )
            return

        await asyncio.sleep(min(poll_interval, remaining))


@router.get("/api/v1/runs/{run_id}/events")
def run_events(
    run_id: str,
    principal: Principal = Depends(_require_documents_read),
    poll_interval: float = Query(
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        ge=0.02,
        le=10.0,
        description="Seconds between database polls.",
    ),
    max_seconds: float = Query(
        default=DEFAULT_MAX_SECONDS,
        ge=0.05,
        le=3600.0,
        description="Maximum stream duration in seconds before a timeout event.",
    ),
) -> StreamingResponse:
    """Stream processing-run status changes as Server-Sent Events."""
    workspace = principal.workspace
    # Validate existence up front so a missing/foreign run yields a real 404
    # rather than an error event inside a 200 stream.
    if _load_snapshot(run_id, workspace) is None:
        raise HTTPException(status_code=404, detail="run_not_found")

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        _event_stream(run_id, workspace, poll_interval, max_seconds),
        media_type="text/event-stream",
        headers=headers,
    )
