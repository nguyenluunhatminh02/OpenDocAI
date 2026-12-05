"""Live S3 protocol tests against moto (Master Plan §9.2).

Unlike ``test_s3_guard.py`` (in-memory fake client, no boto3), these tests
exercise :class:`opendoc_ai.storage.s3.S3ObjectStore` through a real boto3
client talking to moto's in-memory S3.

Everything is import-guarded: the module skips cleanly when ``moto`` or
``boto3`` is unavailable, never fails.
"""

from __future__ import annotations

import pytest

pytest.importorskip("boto3", reason="boto3 required for live S3 tests")
moto = pytest.importorskip("moto", reason="moto required for live S3 tests")

# moto 5 exposes mock_aws; moto 4 exposes mock_s3. Support both.
mock_s3 = getattr(moto, "mock_aws", None) or getattr(moto, "mock_s3", None)
if mock_s3 is None:  # pragma: no cover - only on unusual moto builds
    pytest.skip("moto exposes neither mock_aws nor mock_s3", allow_module_level=True)

from opendoc_ai.storage.presign import PresignError, presign_upload
from opendoc_ai.storage.s3 import S3ObjectStore, validate_object_key

BUCKET = "opendoc-test-bucket"


@pytest.fixture()
def store():
    """An S3ObjectStore backed by a fresh moto-backed bucket."""

    with mock_s3():
        import boto3

        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield S3ObjectStore(BUCKET, client=client)


# ---------------------------------------------------------------------------
# put / get / exists / delete
# ---------------------------------------------------------------------------


def test_put_get_roundtrip(store):
    key = "docs/report.pdf"
    payload = b"%PDF-1.7 hello"

    assert store.put(key, payload, content_type="application/pdf") == key
    assert store.get(key) == payload
    assert store.exists(key) is True


def test_exists_false_for_missing_key(store):
    assert store.exists("docs/missing.pdf") is False


def test_get_missing_key_raises(store):
    with pytest.raises(Exception) as exc_info:
        store.get("docs/missing.pdf")
    # boto3 ClientError carries a 404/NoSuchKey response code.
    response = getattr(exc_info.value, "response", None)
    assert response is not None
    code = response.get("Error", {}).get("Code")
    assert code in {"404", "NoSuchKey", "NotFound"}


def test_delete_removes_object(store):
    key = "tmp/to-delete.bin"
    store.put(key, b"bye")
    assert store.exists(key) is True

    store.delete(key)
    assert store.exists(key) is False


def test_delete_is_idempotent(store):
    """Deleting a missing key is a no-op (matches LocalObjectStore)."""

    store.delete("tmp/never-existed.bin")  # must not raise


def test_put_overwrites_existing(store):
    key = "docs/revision.pdf"
    store.put(key, b"v1")
    store.put(key, b"v2")
    assert store.get(key) == b"v2"


# ---------------------------------------------------------------------------
# put_text / read_text
# ---------------------------------------------------------------------------


def test_put_text_read_text_roundtrip(store):
    text = "Tài liệu: hợp đồng số 01 — đã xử lý."
    key = "artifacts/manifest.txt"

    assert store.put_text(key, text) == key
    assert store.read_text(key) == text


def test_read_text_custom_encoding(store):
    key = "artifacts/latin1.txt"
    store.put("artifacts/latin1.txt", "café".encode("latin-1"))
    assert store.read_text(key, encoding="latin-1") == "café"


# ---------------------------------------------------------------------------
# path traversal rejection (before any client call)
# ---------------------------------------------------------------------------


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
        "bad\x00key",
    ],
)
def test_traversal_rejected_before_client_call(store, key):
    """Traversal/absolute/empty keys raise ValueError, never hit S3."""

    for op in (
        lambda: store.put(key, b"x"),
        lambda: store.get(key),
        lambda: store.exists(key),
        lambda: store.delete(key),
        lambda: store.read_text(key),
        lambda: store.put_text(key, "x"),
    ):
        with pytest.raises(ValueError):
            op()
    # Module-level and class-level validators agree.
    with pytest.raises(ValueError):
        validate_object_key(key)
    with pytest.raises(ValueError):
        S3ObjectStore.validate_key(key)


def test_validate_accepts_normal_keys():
    assert validate_object_key("quarantine/ws_1/upl_abc/file.pdf") == (
        "quarantine/ws_1/upl_abc/file.pdf"
    )


# ---------------------------------------------------------------------------
# presign against moto
# ---------------------------------------------------------------------------


def test_presign_returns_signed_put_url(store):
    key = "quarantine/ws_s3/upl_xyz789/file.pdf"

    result = presign_upload(
        store,
        key=key,
        content_type="application/pdf",
        max_bytes=50 * 1024 * 1024,
        expires_in=900,
    )

    assert result["method"] == "PUT"
    assert BUCKET in result["upload_url"]
    assert key in result["upload_url"]
    assert "X-Amz-Signature" in result["upload_url"] or "Signature" in result["upload_url"]
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert result["max_bytes"] == 50 * 1024 * 1024
    assert "expires_at" in result


def test_presign_rejects_non_quarantine_key(store):
    with pytest.raises(PresignError, match="quarantine/"):
        presign_upload(
            store,
            key="validated/ws_1/doc_1/source.pdf",
            content_type="application/pdf",
            max_bytes=1024,
            expires_in=900,
        )


def test_presign_only_enforces_prefix_store_blocks_traversal(store):
    """presign_upload enforces the quarantine/ prefix; the store blocks traversal.

    presign.py does not call ``validate_object_key``, so a traversal key under
    the quarantine prefix currently produces a URL. The write itself must
    still be rejected by the store layer (the safety property that matters).
    """

    key = "quarantine/../escape.pdf"
    # Prefix check passes, so presigning succeeds today.
    result = presign_upload(
        store,
        key=key,
        content_type="application/pdf",
        max_bytes=1024,
        expires_in=900,
    )
    assert result["method"] == "PUT"

    # But the store refuses to write the traversal key.
    with pytest.raises(ValueError):
        store.put(key, b"evil-bytes")
    with pytest.raises(ValueError):
        store.get(key)
    with pytest.raises(ValueError):
        store.exists(key)
    with pytest.raises(ValueError):
        store.delete(key)
