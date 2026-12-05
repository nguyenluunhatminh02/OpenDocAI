"""Queue protocol and message envelope helpers (Master Plan §9.4).

Every queue implementation (in-memory fake, RabbitMQ, …) satisfies
:class:`QueueProtocol`. Payloads are plain ``dict``s whose JSON form follows
the §9.4 envelope: at minimum ``event_id``, ``event_type``,
``schema_version`` and ``processing_run_id``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

__all__ = [
    "ENVELOPE_REQUIRED_FIELDS",
    "ENVELOPE_SCHEMA_VERSION",
    "Handler",
    "QueueProtocol",
    "build_envelope",
    "validate_envelope",
]

#: Envelope ``schema_version`` is a string ("1.0"), never an int (§9.4).
ENVELOPE_SCHEMA_VERSION = "1.0"

#: Fields every published message must carry (§9.4).
ENVELOPE_REQUIRED_FIELDS: tuple[str, ...] = (
    "event_id",
    "event_type",
    "schema_version",
    "processing_run_id",
)

#: Handler receives one decoded JSON payload (a ``dict``).
Handler = Callable[[dict], None]


@runtime_checkable
class QueueProtocol(Protocol):
    """Transport-agnostic publish/consume contract.

    ``consume`` blocks until ``max_messages`` payloads have been handled
    (or forever when ``max_messages`` is ``None``). ``depth`` returns the
    number of messages waiting, or ``None`` when the queue/backend cannot
    report it.
    """

    def publish(self, queue: str, payload: dict) -> None:
        """Publish ``payload`` to ``queue`` (JSON-encoded by the backend)."""
        ...

    def consume(
        self,
        queue: str,
        handler: Handler,
        *,
        max_messages: int | None = None,
    ) -> None:
        """Deliver payloads from ``queue`` to ``handler`` until done/closed."""
        ...

    def depth(self, queue: str) -> int | None:
        """Return pending message count, or ``None`` if unknown."""
        ...

    def close(self) -> None:
        """Release connections/channels; safe to call more than once."""
        ...


def build_envelope(
    event_type: str,
    processing_run_id: str,
    **fields: Any,
) -> dict:
    """Build a §9.4 envelope with generated ``event_id``/``created_at``.

    Callers pass the event-specific fields (``workspace_id``,
    ``source_object_key``, ``stage``, …) as keyword arguments. Explicit
    ``event_id``/``created_at``/``schema_version`` in ``fields`` win over
    the generated defaults.
    """
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    envelope: dict[str, Any] = {
        "event_id": f"evt_{uuid.uuid4().hex[:16]}",
        "event_type": event_type,
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "processing_run_id": processing_run_id,
        "idempotency_key": fields.pop("idempotency_key", processing_run_id),
        "created_at": now,
    }
    envelope.update(fields)
    return envelope


def validate_envelope(payload: dict) -> list[str]:
    """Return missing/invalid §9.4 envelope field names (empty = valid).

    Checks presence of the required fields, that ``schema_version`` is a
    string, and that ``event_type`` / ``processing_run_id`` are non-empty
    strings.
    """
    errors: list[str] = []
    for field in ENVELOPE_REQUIRED_FIELDS:
        if field not in payload:
            errors.append(f"missing:{field}")
    version = payload.get("schema_version")
    if "schema_version" in payload and not isinstance(version, str):
        errors.append("invalid:schema_version")
    for field in ("event_type", "processing_run_id"):
        value = payload.get(field)
        if field in payload and (not isinstance(value, str) or not value):
            errors.append(f"invalid:{field}")
    return errors
