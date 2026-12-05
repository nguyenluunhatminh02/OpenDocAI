"""Message queue abstraction (Master Plan §9.3–§9.5).

``QueueProtocol`` is the transport-agnostic contract the API/worker talk to;
``RabbitMqQueue`` is the optional RabbitMQ (pika) implementation. The queue
package is never imported eagerly by the worker — wiring is the integrator's
job.
"""

from __future__ import annotations

from opendoc_ai.queue.base import (
    ENVELOPE_REQUIRED_FIELDS,
    ENVELOPE_SCHEMA_VERSION,
    Handler,
    QueueProtocol,
    build_envelope,
    validate_envelope,
)
from opendoc_ai.queue.rabbitmq import RabbitMqQueue, available

__all__ = [
    "ENVELOPE_REQUIRED_FIELDS",
    "ENVELOPE_SCHEMA_VERSION",
    "Handler",
    "QueueProtocol",
    "RabbitMqQueue",
    "available",
    "build_envelope",
    "validate_envelope",
]
