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


def test_rate_limit_settings_document_single_instance() -> None:
    """Source comments on the rate-limit fields must disclose the caveat."""
    from pathlib import Path

    config_path = (
        Path(__file__).resolve().parent.parent
        / "python"
        / "opendoc_ai"
        / "config.py"
    )
    source = config_path.read_text(encoding="utf-8")

    # Slice the comment block immediately above each field.
    per_minute_idx = source.find("rate_limit_per_minute:")
    assert per_minute_idx != -1, "rate_limit_per_minute field missing"
    per_minute_block = source[max(0, per_minute_idx - 300) : per_minute_idx]

    rpm_idx = source.find("rate_limit_rpm:")
    assert rpm_idx != -1, "rate_limit_rpm field missing"
    rpm_block = source[max(0, rpm_idx - 300) : rpm_idx]

    caveat_markers = (
        "per process",
        "per-process",
        "per worker",
        "single-instance",
        "in-memory",
        "shared store",
    )

    for name, block in (
        ("rate_limit_per_minute", per_minute_block),
        ("rate_limit_rpm", rpm_block),
    ):
        lower = block.lower()
        assert any(m in lower for m in caveat_markers), (
            f"comment above {name} must mention the single-instance/"
            f"per-process caveat (in-memory / shared store), got: {block!r}"
        )
        assert any(
            m in lower for m in ("multi-instance", "shared store", "replica")
        ), (
            f"comment above {name} must mention multi-instance/shared-store "
            f"limitation, got: {block!r}"
        )
