"""Tests for the EncryptedObjectStore wrapper and get_store() factory."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

from opendoc_ai.storage.encrypted import EncryptedObjectStore
from opendoc_ai.storage.local import LocalObjectStore


def _make_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


@pytest.fixture()
def local_store(tmp_path):
    return LocalObjectStore(tmp_path / "objects")


def test_put_encrypts_and_get_decrypts(local_store):
    key = _make_key()
    enc = EncryptedObjectStore(local_store, key)
    payload = b"secret document content with diacritics: Tiếng Việt"

    enc.put("runs/run_1/canonical_document", payload)

    # On disk, the bytes are encrypted (not the original payload).
    raw = local_store.get("runs/run_1/canonical_document")
    assert payload not in raw
    assert raw.startswith(b"ODAI")  # magic header

    # get() transparently decrypts.
    assert enc.get("runs/run_1/canonical_document") == payload


def test_read_text_and_put_text_roundtrip(local_store):
    key = _make_key()
    enc = EncryptedObjectStore(local_store, key)
    text = "Hóa đơn giá trị gia tăng\nTổng: 1.100.000 VND"

    enc.put_text("runs/run_2/markdown", text)
    assert enc.read_text("runs/run_2/markdown") == text


def test_exists_delete_delegate(local_store):
    key = _make_key()
    enc = EncryptedObjectStore(local_store, key)
    enc.put("k", b"v")
    assert enc.exists("k")
    enc.delete("k")
    assert not enc.exists("k")


def test_legacy_unencrypted_blob_readable(local_store):
    """get() returns raw bytes when the blob lacks the ODAI magic (migration path)."""
    key = _make_key()
    enc = EncryptedObjectStore(local_store, key)
    legacy = b"%PDF-1.4\nplain unencrypted content"
    local_store.put("legacy/source.pdf", legacy)
    assert enc.get("legacy/source.pdf") == legacy


def test_wrong_key_raises(local_store):
    key1 = _make_key()
    key2 = _make_key()
    enc1 = EncryptedObjectStore(local_store, key1)
    enc2 = EncryptedObjectStore(local_store, key2)

    enc1.put("k", b"secret")
    from opendoc_ai.security.encrypt import EncryptionError

    with pytest.raises(EncryptionError):
        enc2.get("k")


def test_empty_key_rejected(local_store):
    with pytest.raises(ValueError):
        EncryptedObjectStore(local_store, "")


def test_get_store_returns_plain_when_no_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENDOC_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_S3_ENDPOINT", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    from opendoc_ai.storage.factory import get_store

    store = get_store()
    assert isinstance(store, LocalObjectStore)
    config.get_settings.cache_clear()


def test_get_store_wraps_with_encryption_when_key_set(tmp_path, monkeypatch):
    key = _make_key()
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENDOC_ENCRYPTION_KEY", key)
    monkeypatch.delenv("OPENDOC_S3_ENDPOINT", raising=False)

    import opendoc_ai.config as config

    config.get_settings.cache_clear()

    from opendoc_ai.storage.factory import get_store

    store = get_store()
    assert isinstance(store, EncryptedObjectStore)
    assert isinstance(store.inner, LocalObjectStore)
    config.get_settings.cache_clear()


def test_encrypted_roundtrip_via_api(tmp_path, monkeypatch):
    """End-to-end: upload through the API with encryption enabled, verify on-disk bytes are encrypted."""
    key = _make_key()
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_ENCRYPTION_KEY", key)

    import importlib

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)

    from fastapi.testclient import TestClient

    fixture = Path(__file__).parent / "fixtures" / "simple.pdf"
    data = fixture.read_bytes()

    with TestClient(api_app.app) as client:
        resp = client.post(
            "/api/v1/documents",
            files={"file": ("simple.pdf", data, "application/pdf")},
        )
        assert resp.status_code == 202, resp.text

    # The source object on disk must be encrypted (not contain the raw PDF bytes).
    objects_root = tmp_path / "objects"
    validated_files = list(objects_root.rglob("validated/**/source*"))
    assert validated_files, "no validated source file found"
    on_disk = validated_files[0].read_bytes()
    assert data not in on_disk, "source file is not encrypted on disk"
    assert on_disk.startswith(b"ODAI"), "missing ODAI encryption magic"

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
