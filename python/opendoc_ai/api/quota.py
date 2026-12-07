"""Per-workspace storage quota and rate limit (Master Plan §17.2).

Two helpers that the control plane can call at upload time:

* :func:`workspace_usage_bytes` — sum of active document bytes plus artifact
  bytes for a workspace (read-only, no side effects).
* :func:`enforce_quota` — raise :class:`QuotaExceeded` when ``used + incoming``
  would exceed ``OPENDOC_QUOTA_BYTES_PER_WORKSPACE``. No-op when the setting
  is ``None`` or ``0`` (unlimited), matching ``.env.example``.

And a small in-process sliding-window rate limiter:

* :func:`check_rate` — returns ``True`` if the workspace is under
  ``OPENDOC_RATE_LIMIT_RPM`` for the last 60 seconds, ``False`` otherwise.
  No-op (always ``True``) when the setting is ``None`` or ``0`` (unlimited),
  matching ``.env.example``.

These helpers are deliberately *not* mounted into ``app.py``; the integrator
wires them into the upload path.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opendoc_ai.config import get_settings
from opendoc_ai.db.models import Artifact, Document, ProcessingRun


# ---------------------------------------------------------------------------
# Storage quota
# ---------------------------------------------------------------------------


class QuotaExceeded(Exception):
    """Raised when a workspace would exceed its storage quota.

    Attributes mirror the envelope used by ``api/ratelimit.py`` so callers can
    translate this into an HTTP 507 response with a consistent shape.
    """

    def __init__(
        self,
        *,
        used_bytes: int,
        quota_bytes: int,
        incoming_bytes: int,
    ) -> None:
        self.used_bytes = used_bytes
        self.quota_bytes = quota_bytes
        self.incoming_bytes = incoming_bytes
        super().__init__(
            f"storage quota exceeded: used={used_bytes} quota={quota_bytes} incoming={incoming_bytes}"
        )


def workspace_usage_bytes(session: Session, ws_id: str) -> int:
    """Sum of active (non-deleted) document bytes plus artifact bytes for a workspace.

    Artifacts are reached through ``processing_runs.workspace_id`` so that
    derived outputs (markdown, page images, tables, …) count against the
    workspace that owns the source document.
    """
    doc_total = session.scalar(
        select(func.coalesce(func.sum(Document.file_size_bytes), 0)).where(
            Document.workspace_id == ws_id,
            Document.deleted_at.is_(None),
        )
    ) or 0

    art_total = session.scalar(
        select(func.coalesce(func.sum(Artifact.size_bytes), 0)).where(
            Artifact.processing_run_id.in_(
                select(ProcessingRun.id).where(ProcessingRun.workspace_id == ws_id)
            )
        )
    ) or 0

    return int(doc_total) + int(art_total)


def enforce_quota(session: Session, ws_id: str, incoming_bytes: int) -> None:
    """Raise :class:`QuotaExceeded` if ``used + incoming`` exceeds the quota.

    No-op when ``OPENDOC_QUOTA_BYTES_PER_WORKSPACE`` is ``None`` or ``0``
    (both mean unlimited, per ``.env.example``).
    """
    quota = get_settings().quota_bytes_per_workspace
    if quota is None or int(quota) <= 0:
        return
    used = workspace_usage_bytes(session, ws_id)
    incoming = max(0, int(incoming_bytes))
    if used + incoming > int(quota):
        raise QuotaExceeded(
            used_bytes=used,
            quota_bytes=int(quota),
            incoming_bytes=incoming,
        )


# ---------------------------------------------------------------------------
# Sliding-window rate limit (in-process)
# ---------------------------------------------------------------------------


_WINDOW_SECONDS: float = 60.0
_rate_buckets: dict[str, deque[float]] = {}
_rate_clock: Callable[[], float] = time.monotonic


def check_rate(ws_id: str, now: float | None = None) -> bool:
    """Sliding-window rate limit per workspace.

    Returns ``True`` when the request is allowed (and records the hit),
    ``False`` when the workspace has exhausted its per-minute budget.
    Denied requests are *not* recorded, matching ``SlidingWindowRateLimiter``.

    Disabled (always returns ``True``) when ``OPENDOC_RATE_LIMIT_RPM`` is
    ``None`` or ``0`` (both mean unlimited, per ``.env.example``).

    ``now`` is optional and exists for deterministic tests; when omitted the
    process-wide monotonic clock is used.
    """
    limit = get_settings().rate_limit_rpm
    if limit is None or int(limit) <= 0:
        return True

    if now is None:
        now = _rate_clock()

    bucket = _rate_buckets.get(ws_id)
    if bucket is None:
        bucket = deque()
        _rate_buckets[ws_id] = bucket

    cutoff = now - _WINDOW_SECONDS
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()

    if len(bucket) >= int(limit):
        return False

    bucket.append(now)
    return True


def reset_rate_state() -> None:
    """Drop all rate-limit buckets (test isolation)."""
    _rate_buckets.clear()
