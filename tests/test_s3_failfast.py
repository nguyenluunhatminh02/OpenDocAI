"""Fail-fast regression tests for ``get_store()`` when S3 is configured.

Pre-fix behavior swallowed every S3 construction error (including the
``TypeError`` from passing ``endpoint=`` instead of ``endpoint_url=``) and
silently fell back to ``LocalObjectStore`` — data would land on
container-local disk and vanish on redeploy.

These tests fail if that silent fallback is reintroduced: with
``OPENDOC_S3_ENDPOINT`` + ``OPENDOC_S3_BUCKET`` set, ``get_store()`` must
either return an ``S3ObjectStore`` (with ``endpoint_url`` passed through to
boto3) or raise — never quietly return a local store.

Env/cache pattern matches tests/test_encrypted_store.py and
tests/test_storage_factory.py (clear ``get_settings`` cache around each test).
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


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    import opendoc_ai.config as config

    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def _configure_s3(monkeypatch, tmp_path, *, endpoint="http://minio:9000", bucket="test-bucket"):
    """Set S3 env vars (or leave bucket unset when bucket=None) and refresh cache."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENDOC_S3_ENDPOINT", endpoint)
    if bucket is None:
        monkeypatch.delenv("OPENDOC_S3_BUCKET", raising=False)
    else:
        monkeypatch.setenv("OPENDOC_S3_BUCKET", bucket)
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()


def _install_fake_boto3(monkeypatch, *, client_factory=None):
    """Replace the s3 module's boto3 with a recording/controllable fake."""
    from opendoc_ai.storage import s3 as s3_mod

    captured: dict = {}

    def default_factory(service_name, **kwargs):
        captured["service"] = service_name
        captured.update(kwargs)
        return _FakeS3Client()

    factory = client_factory or default_factory
    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", True)
    monkeypatch.setattr(s3_mod, "boto3", SimpleNamespace(client=factory))
    return captured


def test_s3_configured_returns_s3_store_not_local(tmp_path, monkeypatch):
    """Both S3 settings set + working boto3 → S3ObjectStore, never Local."""
    from opendoc_ai.storage.factory import get_store
    from opendoc_ai.storage.s3 import S3ObjectStore

    _configure_s3(monkeypatch, tmp_path)
    _install_fake_boto3(monkeypatch)

    store = get_store()

    assert isinstance(store, S3ObjectStore)
    # The pre-fix code always fell back to Local here (endpoint= TypeError
    # was swallowed by `except Exception`), so this assertion fails on revert.
    assert not isinstance(store, LocalObjectStore)


def test_s3_configured_passes_endpoint_url_kwarg_to_boto3(tmp_path, monkeypatch):
    """boto3.client must receive endpoint_url= — not the old endpoint= kwarg.

    ``S3ObjectStore.__init__`` is keyword-only on ``endpoint_url``; passing
    ``endpoint=`` raises TypeError inside the (now removed) try/except, which
    previously masked the bug as a silent Local fallback.
    """
    from opendoc_ai.storage.factory import get_store
    from opendoc_ai.storage.s3 import S3ObjectStore

    _configure_s3(monkeypatch, tmp_path, endpoint="http://minio:9000")
    captured = _install_fake_boto3(monkeypatch)

    store = get_store()

    assert captured.get("service") == "s3"
    assert captured.get("endpoint_url") == "http://minio:9000"
    # The wrong kwarg name must never reach boto3 (and, more importantly,
    # must not be swallowed into a Local fallback — see the type check below).
    assert "endpoint" not in captured
    assert isinstance(store, S3ObjectStore)


def test_s3_configured_construction_error_propagates(tmp_path, monkeypatch):
    """Any S3 construction failure raises out of get_store() — no silent Local."""
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise Exception("boom")

    _install_fake_boto3(monkeypatch, client_factory=boom)

    # Pre-fix: `except Exception` caught this and returned LocalObjectStore,
    # so pytest.raises would see no exception and fail.
    with pytest.raises(Exception, match="boom"):
        get_store()


def test_s3_configured_missing_boto3_raises_runtime_error(tmp_path, monkeypatch):
    """boto3 absent + S3 configured → RuntimeError mentioning boto3, not Local."""
    from opendoc_ai.storage import s3 as s3_mod
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)
    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", False)
    monkeypatch.setattr(s3_mod, "boto3", None)

    with pytest.raises(RuntimeError, match="boto3"):
        get_store()


def test_s3_configured_failure_never_constructs_local_store(tmp_path, monkeypatch):
    """On S3 construction failure, LocalObjectStore must not even be built.

    Spies on ``factory.LocalObjectStore``: with the fix, the construction
    error propagates before the local branch runs. If the silent-fallback
    ``except`` path comes back, the spy records a call AND get_store() returns
    instead of raising — both assertions below fail.
    """
    import opendoc_ai.storage.factory as factory_mod
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise Exception("boom")

    _install_fake_boto3(monkeypatch, client_factory=boom)

    local_calls: list = []
    real_local = factory_mod.LocalObjectStore

    def spy_local(*args, **kwargs):
        local_calls.append((args, kwargs))
        return real_local(*args, **kwargs)

    monkeypatch.setattr(factory_mod, "LocalObjectStore", spy_local)

    with pytest.raises(Exception, match="boom"):
        get_store()

    assert local_calls == [], "LocalObjectStore must not be constructed when S3 is configured"


def test_partial_s3_config_endpoint_only_uses_local(tmp_path, monkeypatch):
    """Endpoint without bucket → Local (fail-fast applies only when both set)."""
    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path, bucket=None)

    store = get_store()
    assert isinstance(store, LocalObjectStore)


def test_unconfigured_s3_uses_local(tmp_path, monkeypatch):
    """No S3 env vars → LocalObjectStore (default path)."""
    from opendoc_ai.storage.factory import get_store

    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENDOC_S3_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENDOC_S3_BUCKET", raising=False)
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    store = get_store()
    assert isinstance(store, LocalObjectStore)


def test_encryption_key_does_not_mask_s3_failure(tmp_path, monkeypatch):
    """Encryption wrapper must not absorb an S3 construction failure.

    Pre-fix: the S3 TypeError fell back to Local, which was then wrapped in
    EncryptedObjectStore — the operator saw a healthy encrypted store while
    data went to disk. Now the failure must surface even with a key set.
    """
    import base64
    import os

    from opendoc_ai.storage.factory import get_store

    _configure_s3(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "OPENDOC_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode("ascii")
    )

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    def boom(*args, **kwargs):
        raise Exception("boom")

    _install_fake_boto3(monkeypatch, client_factory=boom)

    with pytest.raises(Exception, match="boom"):
        get_store()
