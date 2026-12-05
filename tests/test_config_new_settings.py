"""Tests for the extended Settings fields (message queue, TLS, presign, etc.)."""

from __future__ import annotations

from opendoc_ai.config import Settings


def _defaults() -> Settings:
    return Settings(_env_file=None)


def test_new_settings_defaults() -> None:
    s = _defaults()
    assert s.rabbitmq_url is None
    assert s.rabbitmq_queue == "opendoc.jobs"
    assert s.tls_certfile is None
    assert s.tls_keyfile is None
    assert s.presign_enabled is False
    assert s.presign_expiry_seconds == 900
    assert s.encryption_key is None
    assert s.quota_bytes_per_workspace is None
    assert s.rate_limit_rpm is None
    assert s.idempotency_ttl_seconds == 86400


def test_new_settings_env_override(monkeypatch) -> None:
    monkeypatch.setenv("OPENDOC_RABBITMQ_URL", "amqp://guest:guest@localhost:5672/")
    monkeypatch.setenv("OPENDOC_RABBITMQ_QUEUE", "custom.queue")
    monkeypatch.setenv("OPENDOC_TLS_CERTFILE", "/path/to/cert.pem")
    monkeypatch.setenv("OPENDOC_TLS_KEYFILE", "/path/to/key.pem")
    monkeypatch.setenv("OPENDOC_PRESIGN_ENABLED", "true")
    monkeypatch.setenv("OPENDOC_PRESIGN_EXPIRY_SECONDS", "300")
    monkeypatch.setenv("OPENDOC_ENCRYPTION_KEY", "super-secret-key")
    monkeypatch.setenv("OPENDOC_QUOTA_BYTES_PER_WORKSPACE", "1048576")
    monkeypatch.setenv("OPENDOC_RATE_LIMIT_RPM", "60")
    monkeypatch.setenv("OPENDOC_IDEMPOTENCY_TTL_SECONDS", "3600")

    s = _defaults()
    assert s.rabbitmq_url == "amqp://guest:guest@localhost:5672/"
    assert s.rabbitmq_queue == "custom.queue"
    assert s.tls_certfile == "/path/to/cert.pem"
    assert s.tls_keyfile == "/path/to/key.pem"
    assert s.presign_enabled is True
    assert s.presign_expiry_seconds == 300
    assert s.encryption_key == "super-secret-key"
    assert s.quota_bytes_per_workspace == 1048576
    assert s.rate_limit_rpm == 60
    assert s.idempotency_ttl_seconds == 3600
