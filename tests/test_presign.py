"""Tests for presigned upload URL generation."""

from __future__ import annotations

import pytest

from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.storage.presign import PresignError, presign_upload


def test_local_presign_returns_api_relative_url(tmp_path):
    """LocalObjectStore returns an API-relative URL with sane headers."""

    store = LocalObjectStore(tmp_path / "objects")
    key = "quarantine/ws_1/upl_abc123/random_part.pdf"

    result = presign_upload(
        store,
        key=key,
        content_type="application/pdf",
        max_bytes=50 * 1024 * 1024,
        expires_in=900,
    )

    assert result["method"] == "PUT"
    assert result["upload_url"].startswith("/api/v1/uploads/quarantine/")
    assert "ws_1" in result["upload_url"]
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert result["max_bytes"] == 50 * 1024 * 1024
    assert "expires_at" in result


def test_local_presign_rejects_non_quarantine_key(tmp_path):
    """Keys not starting with quarantine/ are rejected."""

    store = LocalObjectStore(tmp_path / "objects")
    with pytest.raises(PresignError, match="quarantine/"):
        presign_upload(
            store,
            key="validated/ws_1/doc_1/source.pdf",
            content_type="application/pdf",
            max_bytes=1024,
            expires_in=900,
        )


def test_local_presign_headers_include_content_type(tmp_path):
    """The returned headers include the declared content type."""

    store = LocalObjectStore(tmp_path / "objects")
    key = "quarantine/ws_2/upl_def456/another.png"

    result = presign_upload(
        store,
        key=key,
        content_type="image/png",
        max_bytes=10 * 1024 * 1024,
        expires_in=600,
    )

    assert result["headers"]["Content-Type"] == "image/png"
    assert result["method"] == "PUT"


def test_local_presign_expires_at_is_iso8601(tmp_path):
    """The expires_at field is a valid ISO-8601 timestamp."""

    store = LocalObjectStore(tmp_path / "objects")
    key = "quarantine/ws_3/upl_ghi789/file.pdf"

    result = presign_upload(
        store,
        key=key,
        content_type="application/pdf",
        max_bytes=5 * 1024 * 1024,
        expires_in=300,
    )

    # Should be parseable as ISO-8601.
    from datetime import datetime

    dt = datetime.fromisoformat(result["expires_at"])
    assert dt.tzinfo is not None


def test_local_presign_exposes_max_bytes(tmp_path):
    """The advisory max_bytes cap is returned alongside headers."""

    store = LocalObjectStore(tmp_path / "objects")
    key = "quarantine/ws_4/upl_jkl012/doc.pdf"
    max_bytes = 25 * 1024 * 1024

    result = presign_upload(
        store,
        key=key,
        content_type="application/pdf",
        max_bytes=max_bytes,
        expires_in=900,
    )

    assert result["max_bytes"] == max_bytes
    # Content-Length must not be spoofed as a range — the client sets it
    # from the actual body length.
    assert "Content-Length" not in result["headers"]


# ---------------------------------------------------------------------------
# S3 tests: skipped unless boto3 and moto are available.
# ---------------------------------------------------------------------------


def test_s3_presign_generates_real_url():
    """S3ObjectStore generates a real presigned PUT URL.

    Skipped unless boto3 is present AND (moto is importable OR
    OPENDOC_TEST_S3_ENDPOINT is set).
    """

    boto3 = pytest.importorskip("boto3", reason="boto3 required for S3 presign tests")

    import os

    endpoint = os.environ.get("OPENDOC_TEST_S3_ENDPOINT")
    mock_aws = None
    if not endpoint:
        moto = pytest.importorskip(
            "moto", reason="moto (or OPENDOC_TEST_S3_ENDPOINT) required for S3 presign tests"
        )
        mock_aws = getattr(moto, "mock_aws", None) or getattr(moto, "mock_s3", None)
        if mock_aws is None:
            pytest.skip("moto exposes neither mock_aws nor mock_s3")

    from opendoc_ai.storage.s3 import S3ObjectStore

    if endpoint:
        store = S3ObjectStore("test-bucket", endpoint_url=endpoint)
        key = "quarantine/ws_s3/upl_xyz789/file.pdf"
        result = presign_upload(
            store,
            key=key,
            content_type="application/pdf",
            max_bytes=50 * 1024 * 1024,
            expires_in=900,
        )
    else:
        with mock_aws():
            s3_client = boto3.client("s3", region_name="us-east-1")
            s3_client.create_bucket(Bucket="test-bucket")
            store = S3ObjectStore("test-bucket", client=s3_client)
            key = "quarantine/ws_s3/upl_xyz789/file.pdf"
            result = presign_upload(
                store,
                key=key,
                content_type="application/pdf",
                max_bytes=50 * 1024 * 1024,
                expires_in=900,
            )

    assert result["method"] == "PUT"
    # The URL should reference the bucket or an S3 host.
    assert "test-bucket" in result["upload_url"]
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert "expires_at" in result


def test_s3_presign_rejects_non_quarantine_key():
    """S3 presign also validates the quarantine prefix."""

    boto3 = pytest.importorskip("boto3", reason="boto3 required")
    moto = pytest.importorskip(
        "moto", reason="moto (or OPENDOC_TEST_S3_ENDPOINT) required for S3 presign tests"
    )
    mock_aws = getattr(moto, "mock_aws", None) or getattr(moto, "mock_s3", None)
    if mock_aws is None:
        pytest.skip("moto exposes neither mock_aws nor mock_s3")

    from opendoc_ai.storage.s3 import S3ObjectStore

    with mock_aws():
        s3_client = boto3.client("s3", region_name="us-east-1")
        s3_client.create_bucket(Bucket="test-bucket")
        store = S3ObjectStore("test-bucket", client=s3_client)

        with pytest.raises(PresignError, match="quarantine/"):
            presign_upload(
                store,
                key="validated/ws_1/doc_1/source.pdf",
                content_type="application/pdf",
                max_bytes=1024,
                expires_in=900,
            )
