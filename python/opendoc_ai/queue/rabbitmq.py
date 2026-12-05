"""RabbitMQ queue backend via pika (Master Plan §9.3–§9.5).

Optional dependency and optional configuration:

- ``pika`` must be importable — otherwise :func:`available` is ``False`` and
  :class:`RabbitMqQueue` raises a clear ``RuntimeError`` on construction.
- ``OPENDOC_RABBITMQ_URL`` (Settings ``rabbitmq_url``) must be set —
  otherwise :func:`available` is ``False``.

Messages are UTF-8 JSON bodies with the §9.4 envelope fields
(``processing_run_id``, ``event_type``, …). Publishing is persistent
(``delivery_mode=2``) through exchange ``opendoc.jobs`` (§9.4) with the
queue name as routing key; the queue itself is durable.

This module is never imported by the worker — wiring is the integrator's job.
"""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING, Any

from opendoc_ai.config import get_settings
from opendoc_ai.observability.logging import get_logger, log_event
from opendoc_ai.queue.base import Handler, validate_envelope

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pika

_logger = get_logger(__name__)

#: Direct exchange named in Master Plan §9.4 for job events.
DEFAULT_EXCHANGE = "opendoc.jobs"

_PERSISTENT_DELIVERY_MODE = 2


def _load_pika() -> Any | None:
    """Import pika lazily; return ``None`` when unavailable."""
    try:
        import pika  # noqa: PLC0415 - optional dependency, import-guarded
    except ImportError:
        return None
    return pika


def _rabbitmq_url() -> str | None:
    """Resolve the broker URL from env/settings without caching surprises."""
    url = os.environ.get("OPENDOC_RABBITMQ_URL")
    if url:
        return url
    try:
        return get_settings().rabbitmq_url
    except Exception:  # pragma: no cover - settings load failure
        return None


def available() -> bool:
    """True when pika is importable and a broker URL is configured."""
    if _load_pika() is None:
        return False
    return bool(_rabbitmq_url())


class RabbitMqQueue:
    """Blocking RabbitMQ implementation of :class:`QueueProtocol`.

    Raises ``RuntimeError`` when pika is missing or no broker URL is set —
    callers should check :func:`available` first (or catch the error).
    """

    def __init__(self, url: str | None = None, *, exchange: str = DEFAULT_EXCHANGE) -> None:
        pika_mod = _load_pika()
        if pika_mod is None:
            raise RuntimeError(
                "RabbitMqQueue requires the optional 'pika' package "
                "(pip install pika)."
            )
        resolved = url or _rabbitmq_url()
        if not resolved:
            raise RuntimeError(
                "RabbitMqQueue requires OPENDOC_RABBITMQ_URL to be set."
            )
        self._pika = pika_mod
        self._url = resolved
        self._exchange = exchange
        self._connection: Any | None = None
        self._channel: Any | None = None

    # -- connection helpers -------------------------------------------------

    def _ensure_channel(self) -> Any:
        if self._channel is not None and self._channel.is_open:
            return self._channel
        params = self._pika.URLParameters(self._url)
        self._connection = self._pika.BlockingConnection(params)
        self._channel = self._connection.channel()
        self._channel.exchange_declare(
            exchange=self._exchange,
            exchange_type="direct",
            durable=True,
        )
        return self._channel

    def _declare_queue(self, channel: Any, queue: str) -> None:
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(
            queue=queue,
            exchange=self._exchange,
            routing_key=queue,
        )

    # -- QueueProtocol ------------------------------------------------------

    def publish(self, queue: str, payload: dict) -> None:
        """Publish ``payload`` as UTF-8 JSON (persistent, §9.4 envelope)."""
        errors = validate_envelope(payload)
        if errors:
            raise ValueError(f"invalid §9.4 envelope: {', '.join(errors)}")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        channel = self._ensure_channel()
        self._declare_queue(channel, queue)
        channel.basic_publish(
            exchange=self._exchange,
            routing_key=queue,
            body=body,
            properties=self._pika.BasicProperties(
                content_type="application/json",
                delivery_mode=_PERSISTENT_DELIVERY_MODE,
            ),
        )
        log_event(
            _logger,
            "queue.published",
            _level=logging.DEBUG,
            queue=queue,
            processing_run_id=payload.get("processing_run_id"),
            event_type=payload.get("event_type"),
        )

    def consume(
        self,
        queue: str,
        handler: Handler,
        *,
        max_messages: int | None = None,
    ) -> None:
        """Deliver up to ``max_messages`` payloads (``None`` = until closed).

        Each message is JSON-decoded into a ``dict`` and passed to
        ``handler``; ACK only after the handler returns successfully, NACK
        (no requeue) on handler/decode failure so poison messages do not
        loop forever (§9.5 / §19.4).
        """
        channel = self._ensure_channel()
        self._declare_queue(channel, queue)
        processed = 0

        def _on_message(ch: Any, method: Any, _properties: Any, body: bytes) -> None:
            nonlocal processed
            try:
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("payload must be a JSON object")
                handler(payload)
            except Exception:
                log_event(
                    _logger,
                    "queue.handler_failed",
                    _level=logging.ERROR,
                    queue=queue,
                    error_code="QUEUE_HANDLER_ERROR",
                )
                _logger.exception("handler raised; nacking without requeue")
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
                return
            ch.basic_ack(delivery_tag=method.delivery_tag)
            processed += 1
            if max_messages is not None and processed >= max_messages:
                ch.stop_consuming()

        channel.basic_consume(
            queue=queue,
            on_message_callback=_on_message,
            auto_ack=False,
        )
        channel.start_consuming()

    def depth(self, queue: str) -> int | None:
        """Return messages waiting on ``queue``; ``None`` if unreachable."""
        try:
            channel = self._ensure_channel()
            reply = channel.queue_declare(queue=queue, passive=True)
            return int(reply.method.message_count)
        except Exception:
            log_event(
                _logger,
                "queue.depth_unavailable",
                _level=logging.DEBUG,
                queue=queue,
                error_code="QUEUE_DEPTH_UNAVAILABLE",
            )
            return None

    def close(self) -> None:
        """Close channel and connection; idempotent."""
        for obj in (self._channel, self._connection):
            try:
                if obj is not None and getattr(obj, "is_open", False):
                    obj.close()
            except Exception:  # pragma: no cover - best-effort teardown
                pass
        self._channel = None
        self._connection = None
