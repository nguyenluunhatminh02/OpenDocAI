"""Audit event logging (Master Plan §17.4).

Records security-relevant events: download, export, delete, review.
Events are stored in-memory for testing and can be queried by workspace,
event type, or principal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass(frozen=True)
class AuditEvent:
    timestamp: datetime
    workspace: str
    event_type: str
    principal: Optional[str]
    role: str
    resource_type: str
    resource_id: str
    outcome: str
    details: dict = field(default_factory=dict)


_audit_log: list[AuditEvent] = []


def record(
    workspace: str,
    event_type: str,
    role: str,
    resource_type: str,
    resource_id: str,
    outcome: str,
    principal: Optional[str] = None,
    details: Optional[dict] = None,
) -> AuditEvent:
    event = AuditEvent(
        timestamp=datetime.now(timezone.utc),
        workspace=workspace,
        event_type=event_type,
        principal=principal,
        role=role,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome,
        details=details or {},
    )
    _audit_log.append(event)
    return event


def record_download(
    workspace: str,
    role: str,
    document_id: str,
    outcome: str,
    principal: Optional[str] = None,
) -> AuditEvent:
    return record(
        workspace=workspace,
        event_type="download",
        role=role,
        resource_type="document",
        resource_id=document_id,
        outcome=outcome,
        principal=principal,
    )


def record_export(
    workspace: str,
    role: str,
    run_id: str,
    format: str,
    outcome: str,
    principal: Optional[str] = None,
) -> AuditEvent:
    return record(
        workspace=workspace,
        event_type="export",
        role=role,
        resource_type="run",
        resource_id=run_id,
        outcome=outcome,
        principal=principal,
        details={"format": format},
    )


def record_delete(
    workspace: str,
    role: str,
    document_id: str,
    outcome: str,
    principal: Optional[str] = None,
) -> AuditEvent:
    return record(
        workspace=workspace,
        event_type="delete",
        role=role,
        resource_type="document",
        resource_id=document_id,
        outcome=outcome,
        principal=principal,
    )


def record_review(
    workspace: str,
    role: str,
    run_id: str,
    outcome: str,
    principal: Optional[str] = None,
) -> AuditEvent:
    return record(
        workspace=workspace,
        event_type="review",
        role=role,
        resource_type="run",
        resource_id=run_id,
        outcome=outcome,
        principal=principal,
    )


def query(
    workspace: Optional[str] = None,
    event_type: Optional[str] = None,
    role: Optional[str] = None,
    principal: Optional[str] = None,
    outcome: Optional[str] = None,
) -> list[AuditEvent]:
    results = _audit_log
    if workspace is not None:
        results = [e for e in results if e.workspace == workspace]
    if event_type is not None:
        results = [e for e in results if e.event_type == event_type]
    if role is not None:
        results = [e for e in results if e.role == role]
    if principal is not None:
        results = [e for e in results if e.principal == principal]
    if outcome is not None:
        results = [e for e in results if e.outcome == outcome]
    return results


def clear() -> None:
    _audit_log.clear()
