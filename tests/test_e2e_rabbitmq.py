"""E2E: real RabbitMQ broker in Docker — publish / consume / depth.

Starts ``docker run -d --rm -p 5672:5672 rabbitmq:3`` for the duration of
this module, waits up to 90s for the broker to accept AMQP connections, then
exercises :class:`opendoc_ai.queue.rabbitmq.RabbitMqQueue` against it.

SKIP (never fail) when:

- ``pika`` is not importable (optional dependency),
- the Docker CLI/daemon is unavailable,
- ``docker run rabbitmq:3`` fails (e.g. image pull rejected / no network),
- the broker does not become ready within 90s.

The container is always stopped in ``finally`` when this module started it.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator

import pytest

from opendoc_ai.queue.base import ENVELOPE_SCHEMA_VERSION, build_envelope
from opendoc_ai.queue.rabbitmq import RabbitMqQueue, _load_pika

_AMQP_PORT = 5672
_AMQP_URL = f"amqp://guest:guest@127.0.0.1:{_AMQP_PORT}/"
_READY_TIMEOUT_S = 90.0
_DOCKER_RUN_TIMEOUT_S = 90.0


def _docker_cli() -> str | None:
    """Return the docker binary path when the daemon is reachable, else None."""
    path = shutil.which("docker")
    if path is None:
        return None
    try:
        proc = subprocess.run(
            [path, "info"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return path if proc.returncode == 0 else None


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


@pytest.fixture(scope="module")
def rabbitmq() -> Iterator[tuple[str, RabbitMqQueue]]:
    """Start a throwaway RabbitMQ container; yield ``(url, queue)``.

    Always tears the container down (``docker stop``) in ``finally``.
    """
    if _load_pika() is None:
        pytest.skip("optional dependency 'pika' is not installed")

    docker = _docker_cli()
    if docker is None:
        pytest.skip("Docker CLI/daemon unavailable")

    container = f"opendoc-e2e-rmq-{uuid.uuid4().hex[:8]}"
    try:
        proc = subprocess.run(
            [
                docker,
                "run",
                "-d",
                "--rm",
                "-p",
                f"{_AMQP_PORT}:5672",
                "--name",
                container,
                "rabbitmq:3",
            ],
            capture_output=True,
            text=True,
            timeout=_DOCKER_RUN_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.skip(
            f"docker run rabbitmq:3 did not finish within "
            f"{_DOCKER_RUN_TIMEOUT_S:.0f}s (image pull?)"
        )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        pytest.skip(f"could not start rabbitmq:3 container: {detail}")

    queue: RabbitMqQueue | None = None
    try:
        deadline = time.monotonic() + _READY_TIMEOUT_S
        last_error = "broker never opened port 5672"
        while time.monotonic() < deadline:
            if not _port_open("127.0.0.1", _AMQP_PORT):
                time.sleep(1.0)
                continue
            try:
                candidate = RabbitMqQueue(url=_AMQP_URL)
                candidate._ensure_channel()  # real AMQP handshake
            except Exception as exc:  # broker still booting
                last_error = str(exc)
                time.sleep(1.0)
                continue
            queue = candidate
            break
        if queue is None:
            pytest.skip(
                f"RabbitMQ not ready within {_READY_TIMEOUT_S:.0f}s: {last_error}"
            )

        yield _AMQP_URL, queue
    finally:
        if queue is not None:
            queue.close()
        subprocess.run(
            [docker, "stop", container],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


def test_rabbitmq_publish_consume_depth_roundtrip(
    rabbitmq: tuple[str, RabbitMqQueue],
) -> None:
    """Publish a §9.4 envelope, assert depth, consume it back, assert fields."""
    _url, q = rabbitmq
    queue_name = f"opendoc.e2e.{uuid.uuid4().hex[:12]}"

    payload = build_envelope(
        "document.process.requested",
        "run_e2e_rm_1",
        workspace_id="ws_e2e",
        document_id="doc_e2e",
        attempt=1,
        max_attempts=3,
        note="Tiến độ OCR e2e",
    )

    # Empty queue: depth is 0 (declare happens on first publish/consume).
    assert q.depth(queue_name) in (None, 0)

    q.publish(queue_name, payload)
    assert q.depth(queue_name) == 1

    seen: list[dict] = []
    q.consume(queue_name, seen.append, max_messages=1)

    assert len(seen) == 1
    got = seen[0]
    assert got["processing_run_id"] == "run_e2e_rm_1"
    assert got["event_type"] == "document.process.requested"
    assert got["schema_version"] == "1.0"
    assert got["schema_version"] == ENVELOPE_SCHEMA_VERSION
    assert got["event_id"] == payload["event_id"]
    assert got["note"] == "Tiến độ OCR e2e"

    # Message was ACKed — queue drained.
    assert q.depth(queue_name) == 0


def test_rabbitmq_depth_tracks_multiple_messages(
    rabbitmq: tuple[str, RabbitMqQueue],
) -> None:
    """depth() reflects pending count until they are consumed."""
    _url, q = rabbitmq
    queue_name = f"opendoc.e2e.depth.{uuid.uuid4().hex[:12]}"

    for i in range(3):
        q.publish(
            queue_name,
            build_envelope("document.process.progress", f"run_depth_{i}"),
        )
    assert q.depth(queue_name) == 3

    seen: list[dict] = []
    q.consume(queue_name, seen.append, max_messages=3)
    assert len(seen) == 3
    assert [m["processing_run_id"] for m in seen] == [
        "run_depth_0",
        "run_depth_1",
        "run_depth_2",
    ]
    assert q.depth(queue_name) == 0
