"""Tests for get_store() factory: S3 selection and fail-fast behavior.

When ``OPENDOC_S3_ENDPOINT`` + ``OPENDOC_S3_BUCKET`` are configured, a failure
to construct the S3 store must propagate (fail fast) instead of silently
falling back to LocalObjectStore — silent fallback would write data to
container-local disk where it is lost on redeploy.

Follows the env/cache pattern from tests/test_encrypted_store.py:85-98.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from opendoc_ai.storage.local import LocalObjectStore


class _FakeS3Client:
    """Minimal in-memory stand-in for a boto3 S3 client (no network)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket, Key, Body, ContentType=None):  # noqa: N803
        self.objects[Key] = bytes(Body)
        return {}

    def get_object(self, *, Bucket, Key):  # noqa: N803
        raise NotImplementedError

    def head_object(self, *, Bucket, Key):  # noqa: N803
        return {}

    def delete_object(self, *, Bucket, Key):  # noqa: N803
        self.objects.pop(Key, None)
        return {}


@pytest.fixture()
def _clear_settings_cache():
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def _configure_s3(monkeypatch, tmp_path, endpoint="http://minio:9000", bucket="test-bucket"):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENDOC_S3_ENDPOINT", endpoint)
    monkeypatch.setenv("OPENDOC_S3_BUCKET", bucket)
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()


def test_get_store_returns_s3_when_configured(tmp_path, monkeypatch, _clear_settings_cache):
    """Configured S3 returns S3ObjectStore, with endpoint_url passed through."""
    from opendoc_ai.storage import s3 as s3_mod
    from opendoc_ai.storage.factory import get_store
    from opendoc_ai.storage.s3 import S3ObjectStore

    _configure_s3(monkeypatch, tmp_path)

    captured: dict = {}

    def fake_client(service_name, **kwargs):
        captured["service"] = service_name
        captured.update(kwargs)
        return _FakeS3Client()

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", True)
    monkeypatch.setattr(s3_mod, "boto3", SimpleNamespace(client=fake_client))

    store = get_store()

    assert isinstance(store, S3ObjectStore)
    assert not isinstance(store, LocalObjectStore)
    # Locks the endpoint_url kwarg fix (endpoint= would raise TypeError).
    assert captured["service"] == "s3"
    assert captured["endpoint_url"] == "http://minio:9000"


def test_get_store_fails_fast_when_s3_configured_and_boto3_missing(
    tmp_path, monkeypatch, _clear_settings_cache
):
    """boto3 missing + S3 configured raises; never silently returns Local."""
    from opendoc_ai.storage import s3 as s3_mod
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", False)
    monkeypatch.setattr(s3_mod, "boto3", None)

    with pytest.raises(RuntimeError, match="boto3"):
        get_store()


def test_get_store_fails_fast_when_s3_construction_raises(
    tmp_path, monkeypatch, _clear_settings_cache
):
    """Any construction error propagates (the removed except Exception path)."""
    from opendoc_ai.storage import s3 as s3_mod
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise Exception("boom")

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", True)
    monkeypatch.setattr(s3_mod, "boto3", SimpleNamespace(client=boom))

    with pytest.raises(Exception, match="boom"):
        get_store()
    # Never falls back to LocalObjectStore — the call raised instead of returning.


def test_get_store_local_when_only_endpoint_set(tmp_path, monkeypatch, _clear_settings_cache):
    """Partial config (endpoint without bucket) still uses Local — fail-fast
    applies only when both S3 settings are present."""
    from opendoc_ai.storage.factory import get_store

    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENDOC_S3_ENDPOINT", "http://minio:9000")
    monkeypatch.delenv("OPENDOC_S3_BUCKET", raising=False)
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    store = get_store()
    assert isinstance(store, LocalObjectStore)


def test_get_store_local_when_s3_unconfigured(tmp_path, monkeypatch, _clear_settings_cache):
    """No S3 env vars at all → LocalObjectStore (mirror of the encrypted-store test)."""
    from opendoc_ai.storage.factory import get_store

    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENDOC_S3_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENDOC_S3_BUCKET", raising=False)
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    store = get_store()
    assert isinstance(store, LocalObjectStore)
