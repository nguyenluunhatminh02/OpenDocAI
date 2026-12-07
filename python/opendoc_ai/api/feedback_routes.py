"""Human feedback loop API (Phase 3.8).

Structured field-level corrections on processing runs, stored in the
``field_corrections`` table. Separate from the freeform ``/review`` event
endpoint: feedback is typed field corrections, review is unstructured notes.
"""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from opendoc_ai.api.authz import Principal, require_authorization
from opendoc_ai.db import get_session
from opendoc_ai.db.models import FieldCorrection
from opendoc_ai.db.repository import ensure_workspace, get_run

router = APIRouter()


# ---------------------------------------------------------------------------
# Authorization dependencies
# ---------------------------------------------------------------------------


def _require_review_write(request: Request) -> Principal:
    """Feedback writes use the same permission as /review."""
    return require_authorization(request, "review:write")


def _require_documents_read(request: Request) -> Principal:
    """Feedback reads use documents:read (same as other run reads)."""
    return require_authorization(request, "documents:read")


# ---------------------------------------------------------------------------
# Request/Response models
# ---------------------------------------------------------------------------


class CorrectionInput(BaseModel):
    field_name: str = Field(..., min_length=1, max_length=255)
    old_value: Optional[str] = None
    new_value: str = Field(..., min_length=1)


class FeedbackSaveRequest(BaseModel):
    corrections: list[CorrectionInput] = Field(..., min_length=1)

    @field_validator("corrections")
    @classmethod
    def corrections_not_empty(cls, v: list[CorrectionInput]) -> list[CorrectionInput]:
        if not v:
            raise ValueError("corrections must not be empty")
        return v


class CorrectionResponse(BaseModel):
    id: str
    field_name: str
    old_value: Optional[str]
    new_value: str
    corrected_by: Optional[str]
    created_at: str


class FeedbackSaveResponse(BaseModel):
    saved: int
    ids: list[str]


class FeedbackListResponse(BaseModel):
    corrections: list[CorrectionResponse]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/api/v1/runs/{run_id}/feedback")
async def save_feedback(
    run_id: str,
    body: FeedbackSaveRequest,
    principal: Principal = Depends(_require_review_write),
):
    """Save field-level corrections for a processing run."""
    workspace = principal.workspace

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")

        saved_ids = []
        for corr in body.corrections:
            fc = FieldCorrection(
                id=f"fc_{uuid.uuid4().hex[:16]}",
                run_id=run_id,
                workspace_id=ws.id,
                field_name=corr.field_name,
                old_value=corr.old_value,
                new_value=corr.new_value,
                corrected_by=principal.principal_id,
            )
            session.add(fc)
            saved_ids.append(fc.id)

        session.flush()

    return FeedbackSaveResponse(saved=len(saved_ids), ids=saved_ids)


@router.get("/api/v1/runs/{run_id}/feedback")
def list_feedback(
    run_id: str,
    principal: Principal = Depends(_require_documents_read),
):
    """List all field corrections for a processing run."""
    workspace = principal.workspace

    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        run = get_run(session, run_id, ws.id)
        if run is None:
            raise HTTPException(status_code=404, detail="run_not_found")

        stmt = (
            select(FieldCorrection)
            .where(
                FieldCorrection.run_id == run_id,
                FieldCorrection.workspace_id == ws.id,
            )
            .order_by(FieldCorrection.created_at.asc())
        )
        corrections = list(session.scalars(stmt).all())

    return FeedbackListResponse(
        corrections=[
            CorrectionResponse(
                id=fc.id,
                field_name=fc.field_name,
                old_value=fc.old_value,
                new_value=fc.new_value,
                corrected_by=fc.corrected_by,
                created_at=fc.created_at.isoformat(),
            )
            for fc in corrections
        ]
    )
