"""Tests for the boto3-guarded S3ObjectStore.

No network calls: the protocol test injects an in-memory fake client, and the
guard/key tests never construct a real client.
"""

from __future__ import annotations

import pytest

from opendoc_ai.storage import s3 as s3_mod
from opendoc_ai.storage.s3 import S3ObjectStore, validate_object_key


class _FakeBody:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _FakeClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3Client:
    """Minimal in-memory stand-in for a boto3 S3 client."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    def put_object(self, *, Bucket, Key, Body, ContentType=None):  # noqa: N803
        self.objects[Key] = bytes(Body)
        if ContentType is not None:
            self.content_types[Key] = ContentType
        return {}

    def get_object(self, *, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise _FakeClientError("NoSuchKey")
        return {"Body": _FakeBody(self.objects[Key])}

    def head_object(self, *, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise _FakeClientError("404")
        return {}

    def delete_object(self, *, Bucket, Key):  # noqa: N803
        self.objects.pop(Key, None)
        return {}


def test_guard_available_false_without_boto3(monkeypatch):
    """The module imports and the guard reports unavailable without boto3."""

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", False)
    store = S3ObjectStore("bucket", client=_FakeS3Client())
    assert store.available is False


def test_construct_without_boto3_raises_clear_error(monkeypatch):
    """Constructing without a client raises a clear, actionable error."""

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="boto3"):
        S3ObjectStore("bucket")


@pytest.mark.parametrize(
    "key",
    [
        "/etc/passwd",
        "../escape.txt",
        "nested/../../escape.txt",
        "nested/..",
        "C:/windows/win.ini",
        "..\\escape.txt",
        "",
        "   ",
    ],
)
def test_key_traversal_rejected(key):
    """Absolute paths, traversal segments and empty keys are rejected."""

    with pytest.raises(ValueError):
        validate_object_key(key)
    # Exposed identically on the class.
    with pytest.raises(ValueError):
        S3ObjectStore.validate_key(key)


def test_roundtrip_with_injected_client(monkeypatch):
    """Full protocol works against a fake client, without network or boto3."""

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", True)
    client = _FakeS3Client()
    store = S3ObjectStore("test-bucket", client=client)

    assert store.available is True
    assert store.put("docs/a.pdf", b"%PDF-1.7", content_type="application/pdf") == "docs/a.pdf"
    assert store.get("docs/a.pdf") == b"%PDF-1.7"
    assert store.exists("docs/a.pdf") is True
    assert store.exists("docs/missing.pdf") is False
    assert client.content_types["docs/a.pdf"] == "application/pdf"

    store.delete("docs/a.pdf")
    assert store.exists("docs/a.pdf") is False
    # Delete is idempotent, matching LocalObjectStore semantics.
    store.delete("docs/a.pdf")


def test_text_helpers_roundtrip(monkeypatch):
    """put_text/read_text preserve UTF-8 Vietnamese diacritics."""

    monkeypatch.setattr(s3_mod, "_BOTO3_AVAILABLE", True)
    client = _FakeS3Client()
    store = S3ObjectStore("test-bucket", client=client)

    text = "Tài liệu: hợp đồng số 01 — đã xử lý."
    assert store.put_text("artifacts/manifest.txt", text) == "artifacts/manifest.txt"
    assert store.read_text("artifacts/manifest.txt") == text
    assert client.content_types["artifacts/manifest.txt"] == "text/plain; charset=utf-8"
