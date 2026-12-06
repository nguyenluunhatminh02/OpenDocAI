"""Queue protocol contract + optional RabbitMQ backend (Master Plan §9.3–§9.5).

Contract tests run against an in-memory :class:`QueueProtocol` fake (always).
RabbitMQ tests SKIP when pika or ``OPENDOC_RABBITMQ_URL`` is missing, or when
the broker is unreachable — never fail on missing optional infra.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from opendoc_ai.queue.base import (
    ENVELOPE_SCHEMA_VERSION,
    QueueProtocol,
    build_envelope,
    validate_envelope,
)
from opendoc_ai.queue.rabbitmq import RabbitMqQueue, available, _load_pika


class InMemoryQueue:
    """Fake Queue implementing QueueProtocol for contract tests."""

    def __init__(self) -> None:
        self._queues: dict[str, list[dict]] = {}
        self._closed = False

    def publish(self, queue: str, payload: dict) -> None:
        if self._closed:
            raise RuntimeError("queue closed")
        # Round-trip through JSON to match real backend encoding.
        body = json.loads(json.dumps(payload, ensure_ascii=False))
        self._queues.setdefault(queue, []).append(body)

    def consume(
        self,
        queue: str,
        handler: Any,
        *,
        max_messages: int | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("queue closed")
        pending = self._queues.setdefault(queue, [])
        handled = 0
        while pending and (max_messages is None or handled < max_messages):
            handler(pending.pop(0))
            handled += 1

    def depth(self, queue: str) -> int | None:
        if self._closed:
            return None
        return len(self._queues.get(queue, []))

    def close(self) -> None:
        self._closed = True
        self._queues.clear()


def _envelope(**overrides: Any) -> dict:
    base = {
        "event_type": "document.process.requested",
        "processing_run_id": "run_q1",
        "workspace_id": "ws_01",
        "document_id": "doc_01",
        "document_version_id": "dv_01",
        "source_object_key": "ws_01/doc_01/dv_01/source.pdf",
        "pipeline_profile": "balanced-v1",
        "attempt": 1,
        "max_attempts": 3,
        "idempotency_key": "run_q1",
    }
    base.update(overrides)
    return build_envelope(**base)


# --- Protocol contract (in-memory fake) ------------------------------------


def test_in_memory_queue_satisfies_protocol() -> None:
    assert isinstance(InMemoryQueue(), QueueProtocol)


def test_publish_consume_depth_close_contract() -> None:
    q: QueueProtocol = InMemoryQueue()
    assert q.depth("opendoc.jobs") == 0

    payload = _envelope()
    q.publish("opendoc.jobs", payload)
    assert q.depth("opendoc.jobs") == 1

    # Unicode (Vietnamese diacritics) survives the JSON round-trip.
    q.publish(
        "opendoc.jobs",
        _envelope(event_type="document.process.progress", stage="ocr", note="Tiến độ OCR"),
    )
    assert q.depth("opendoc.jobs") == 2

    seen: list[dict] = []
    q.consume("opendoc.jobs", seen.append, max_messages=2)
    assert len(seen) == 2
    assert seen[0]["processing_run_id"] == "run_q1"
    assert seen[0]["event_type"] == "document.process.requested"
    assert seen[0]["schema_version"] == ENVELOPE_SCHEMA_VERSION
    assert seen[1]["note"] == "Tiến độ OCR"
    assert q.depth("opendoc.jobs") == 0

    q.close()
    assert q.depth("opendoc.jobs") is None
    with pytest.raises(RuntimeError):
        q.publish("opendoc.jobs", payload)


def test_consume_respects_max_messages() -> None:
    q: QueueProtocol = InMemoryQueue()
    for i in range(3):
        q.publish("jobs", _envelope(processing_run_id=f"run_{i}"))
    seen: list[dict] = []
    q.consume("jobs", seen.append, max_messages=2)
    assert len(seen) == 2
    assert q.depth("jobs") == 1


def test_envelope_helpers() -> None:
    env = build_envelope(
        "document.process.succeeded",
        "run_ok",
        artifact_keys=["canonical_document"],
        quality_status="succeeded",
    )
    assert validate_envelope(env) == []
    assert env["schema_version"] == "1.0"
    assert env["idempotency_key"] == "run_ok"
    assert env["event_id"].startswith("evt_")
    assert env["created_at"].endswith("Z")

    bad = {"event_type": "x"}
    errors = validate_envelope(bad)
    assert "missing:processing_run_id" in errors
    assert "missing:schema_version" in errors
    assert validate_envelope({**env, "schema_version": 1}) == ["invalid:schema_version"]


# --- RabbitMQ availability (no broker required) ----------------------------


def test_available_false_without_url(monkeypatch) -> None:
    if _load_pika() is None:
        pytest.skip("optional dependency 'pika' is not installed")
    monkeypatch.delenv("OPENDOC_RABBITMQ_URL", raising=False)
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    # pika is installed in this env; without a URL available() must be False.
    if available():
        # Settings file may still carry a URL; force Settings to None.
        monkeypatch.setattr(
            "opendoc_ai.queue.rabbitmq._rabbitmq_url",
            lambda: None,
        )
    assert available() is False

    with pytest.raises(RuntimeError, match="OPENDOC_RABBITMQ_URL"):
        RabbitMqQueue()
    config.get_settings.cache_clear()


def test_available_false_when_pika_missing(monkeypatch) -> None:
    """Without pika, available() is False and construction names pika."""
    monkeypatch.setattr("opendoc_ai.queue.rabbitmq._load_pika", lambda: None)
    assert available() is False
    with pytest.raises(RuntimeError, match="pika"):
        RabbitMqQueue()


def test_rabbitmq_class_exposes_protocol_methods() -> None:
    for name in ("publish", "consume", "depth", "close"):
        assert callable(getattr(RabbitMqQueue, name))


def test_publish_rejects_invalid_envelope(monkeypatch) -> None:
    """Envelope validation runs before any broker I/O."""
    if not available():
        pytest.skip("pika or OPENDOC_RABBITMQ_URL not configured")
    # Construct without connecting: monkeypatch _ensure_channel.
    q = RabbitMqQueue.__new__(RabbitMqQueue)
    q._pika = None  # type: ignore[attr-defined]
    q._url = "amqp://unused"  # type: ignore[attr-defined]
    q._exchange = "opendoc.jobs"  # type: ignore[attr-defined]
    q._connection = None  # type: ignore[attr-defined]
    q._channel = None  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match="envelope"):
        q.publish("jobs", {"nope": True})


# --- Live broker (skip without URL / unreachable broker) --------------------


def _connect_or_skip() -> RabbitMqQueue:
    if not available():
        pytest.skip("pika or OPENDOC_RABBITMQ_URL not available")
    try:
        q = RabbitMqQueue()
        # Force a real connection attempt.
        q._ensure_channel()
    except Exception as exc:  # broker down / wrong credentials
        pytest.skip(f"RabbitMQ broker unreachable: {exc}")
    return q


def test_rabbitmq_publish_consume_roundtrip() -> None:
    q = _connect_or_skip()
    try:
        queue_name = "opendoc.jobs.test"
        payload = _envelope(
            processing_run_id="run_live_1",
            event_type="document.process.requested",
        )
        # Depth before: may create queue via passive miss -> None or 0.
        q.publish(queue_name, payload)
        assert q.depth(queue_name) in (None, 0, 1)

        seen: list[dict] = []
        q.consume(queue_name, seen.append, max_messages=1)
        assert len(seen) == 1
        assert seen[0]["processing_run_id"] == "run_live_1"
        assert seen[0]["event_type"] == "document.process.requested"
    finally:
        q.close()


def test_rabbitmq_close_idempotent() -> None:
    q = _connect_or_skip()
    try:
        q.close()
        q.close()  # second close must not raise
    finally:
        pass
