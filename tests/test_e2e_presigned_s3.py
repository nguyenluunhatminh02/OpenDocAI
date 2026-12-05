"""End-to-end presigned S3 upload against a moto bucket (no network).

Covers the Master Plan §13.2 quarantine flow over an S3-backed store:

1. :func:`opendoc_ai.storage.presign.presign_upload` mints a real presigned
   PUT for a ``quarantine/`` key on an :class:`S3ObjectStore`.
2. The bytes are uploaded with boto3 (and, in one test, by PUT-ing the
   presigned URL itself).
3. The object is readable back through :class:`S3ObjectStore`.
4. ``presign_upload`` refuses keys outside the ``quarantine/`` prefix.
5. :func:`opendoc_ai.storage.quarantine.promote_from_quarantine` moves the
   object to ``validated/``.

Everything is import-guarded: the module skips cleanly when ``moto`` or
``boto3`` is unavailable, and never touches the network (moto intercepts both
botocore and ``requests``; ``urllib`` is deliberately not used because it is
not intercepted and would hit the real endpoint).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytest.importorskip("boto3", reason="boto3 required for presigned S3 e2e tests")
moto = pytest.importorskip("moto", reason="moto required for presigned S3 e2e tests")

# moto 5 exposes mock_aws; moto 4 exposes mock_s3. Support both.
mock_aws = getattr(moto, "mock_aws", None) or getattr(moto, "mock_s3", None)
if mock_aws is None:  # pragma: no cover - only on unusual moto builds
    pytest.skip("moto exposes neither mock_aws nor mock_s3", allow_module_level=True)

from opendoc_ai.storage.presign import PresignError, presign_upload
from opendoc_ai.storage.quarantine import (
    QUARANTINE_PREFIX,
    VALIDATED_PREFIX,
    generate_internal_key,
    promote_from_quarantine,
)
from opendoc_ai.storage.s3 import S3ObjectStore

BUCKET = "opendoc-e2e-bucket"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def s3():
    """Yield ``(store, boto3_client)`` backed by a fresh in-memory bucket."""

    with mock_aws():
        import boto3

        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield S3ObjectStore(BUCKET, client=client), client


def _presign(store: S3ObjectStore, key: str, *, content_type: str = "application/pdf") -> dict:
    return presign_upload(
        store,
        key=key,
        content_type=content_type,
        max_bytes=50 * 1024 * 1024,
        expires_in=900,
    )


def _promote(store: S3ObjectStore, key: str, *, filename: str = "simple.pdf"):
    return promote_from_quarantine(
        store,
        key,
        workspace_id="ws_e2e",
        document_id="doc_e2e",
        document_version_id="dv_e2e",
        filename=filename,
        declared_mime="application/pdf",
    )


# ---------------------------------------------------------------------------
# presign_upload against S3ObjectStore
# ---------------------------------------------------------------------------


def test_presign_upload_returns_signed_put_url(s3):
    """presign_upload mints a real signed PUT URL for a quarantine key."""

    store, _client = s3
    key = generate_internal_key("ws_e2e", "upl_e2e", "simple.pdf")

    result = _presign(store, key)

    assert key.startswith(QUARANTINE_PREFIX)
    assert result["method"] == "PUT"
    assert BUCKET in result["upload_url"]
    # The key's quarantine/ prefix survives into the URL path.
    assert QUARANTINE_PREFIX in result["upload_url"]
    assert "X-Amz-Signature" in result["upload_url"] or "Signature" in result["upload_url"]
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert result["max_bytes"] == 50 * 1024 * 1024
    assert "expires_at" in result


def test_presign_upload_enforces_quarantine_prefix(s3):
    """Only ``quarantine/`` keys can be presigned; ``validated/`` is rejected."""

    store, _client = s3

    with pytest.raises(PresignError) as exc:
        _presign(store, "validated/ws_e2e/doc_e2e/source.pdf")
    assert exc.value.code == "INVALID_PREFIX"
    assert "quarantine/" in exc.value.message


# ---------------------------------------------------------------------------
# PUT the bytes, then read them back
# ---------------------------------------------------------------------------


def test_boto3_put_to_presigned_key_is_readable(s3):
    """PUT bytes with boto3, then read them back through the store."""

    store, client = s3
    pdf = (FIXTURES / "simple.pdf").read_bytes()
    key = generate_internal_key("ws_e2e", "upl_e2e", "simple.pdf")

    presigned = _presign(store, key)
    assert QUARANTINE_PREFIX in presigned["upload_url"]

    # Perform the upload PUT with boto3 (moto intercepts botocore; no network).
    client.put_object(Bucket=BUCKET, Key=key, Body=pdf, ContentType="application/pdf")

    assert store.exists(key) is True
    assert store.get(key) == pdf
    assert key.startswith(QUARANTINE_PREFIX)


def test_presigned_url_http_put_then_readable(s3):
    """True presigned e2e: PUT the bytes to the presigned URL, then read back.

    ``requests`` is import-guarded; moto's ``responses`` layer intercepts the
    call, so no network traffic leaves the process.
    """

    requests = pytest.importorskip(
        "requests", reason="requests required to PUT to the presigned URL"
    )
    store, _client = s3
    pdf = (FIXTURES / "simple.pdf").read_bytes()
    key = generate_internal_key("ws_e2e", "upl_e2e", "simple.pdf")

    presigned = _presign(store, key)

    resp = requests.put(
        presigned["upload_url"],
        data=pdf,
        headers=presigned["headers"],
        timeout=10,
    )

    assert resp.status_code == 200
    assert store.exists(key) is True
    assert store.get(key) == pdf


# ---------------------------------------------------------------------------
# promote quarantine/ -> validated/
# ---------------------------------------------------------------------------


def test_promote_from_quarantine_to_validated(s3):
    """A boto3-uploaded quarantine object promotes into ``validated/``."""

    store, client = s3
    pdf = (FIXTURES / "simple.pdf").read_bytes()
    key = generate_internal_key("ws_e2e", "upl_e2e", "simple.pdf")
    client.put_object(Bucket=BUCKET, Key=key, Body=pdf, ContentType="application/pdf")

    promoted = _promote(store, key)

    assert promoted.validated_key.startswith(VALIDATED_PREFIX)
    assert "ws_e2e" in promoted.validated_key
    assert "doc_e2e" in promoted.validated_key
    assert promoted.validated_key.endswith(".pdf")
    assert promoted.mime_type == "application/pdf"
    assert promoted.page_count == 1
    assert promoted.size_bytes == len(pdf)
    assert promoted.sha256 == hashlib.sha256(pdf).hexdigest()

    # Source moved out of quarantine; bytes preserved under validated/.
    assert store.exists(key) is False
    assert store.get(promoted.validated_key) == pdf


def test_presigned_put_then_promote_roundtrip(s3):
    """Full roundtrip: presign -> PUT to the URL -> promote -> validated/."""

    requests = pytest.importorskip(
        "requests", reason="requests required to PUT to the presigned URL"
    )
    store, _client = s3
    pdf = (FIXTURES / "simple.pdf").read_bytes()
    key = generate_internal_key("ws_e2e", "upl_e2e", "simple.pdf")

    presigned = _presign(store, key)
    resp = requests.put(
        presigned["upload_url"],
        data=pdf,
        headers=presigned["headers"],
        timeout=10,
    )
    assert resp.status_code == 200

    promoted = _promote(store, key)

    assert promoted.validated_key.startswith(VALIDATED_PREFIX)
    assert store.exists(key) is False
    assert store.get(promoted.validated_key) == pdf
    assert promoted.sha256 == hashlib.sha256(pdf).hexdigest()
